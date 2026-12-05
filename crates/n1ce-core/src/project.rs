use crate::*;
use serde::{Deserialize, Serialize};
use std::{
    collections::{BTreeMap, HashSet},
    fs::File,
    io::{Cursor, Read, Seek, Write},
    path::Path,
    sync::Arc,
};
use zip::{ZipArchive, ZipWriter, write::SimpleFileOptions};

const FORMAT: &str = "N1cePDF Project";
const MAX_PROJECT_BYTES: u64 = 512 * 1024 * 1024;
const MAX_MANIFEST_BYTES: u64 = 32 * 1024 * 1024;
const MAX_ENTRIES: usize = 20_000;

#[derive(Serialize, Deserialize)]
struct Manifest {
    format: String,
    version: u32,
    document: Document,
    assets: BTreeMap<String, String>,
    source_pdf: Option<String>,
}

/// Produce the same project container used for .n1pdf files and PDF attachments.
pub fn encode_project(document: &Document) -> Result<Vec<u8>> {
    document.validate()?;
    let assets: BTreeMap<_, _> = document
        .assets
        .keys()
        .enumerate()
        .map(|(index, key)| (key.clone(), format!("assets/{index:06}.bin")))
        .collect();
    if assets.len() + 2 > MAX_ENTRIES {
        return Err(CoreError::Archive("Too many project assets".into()));
    }
    let manifest = Manifest {
        format: FORMAT.into(),
        version: PROJECT_SCHEMA_VERSION,
        document: document.clone(),
        assets,
        source_pdf: document.source_pdf.as_ref().map(|_| "source.pdf".into()),
    };
    let manifest_bytes = serde_json::to_vec(&manifest)?;
    if manifest_bytes.len() as u64 > MAX_MANIFEST_BYTES {
        return Err(CoreError::Archive(
            "Project metadata exceeds the size limit".into(),
        ));
    }
    let total_bytes = document
        .assets
        .values()
        .try_fold(manifest_bytes.len() as u64, |total, asset| {
            total.checked_add(asset.bytes.len() as u64)
        })
        .and_then(|total| {
            total.checked_add(document.source_pdf.as_ref().map_or(0, |p| p.len() as u64))
        })
        .ok_or_else(|| CoreError::Archive("Project size overflow".into()))?;
    if total_bytes > MAX_PROJECT_BYTES {
        return Err(CoreError::Archive(
            "Expanded project exceeds 512 MiB".into(),
        ));
    }
    let mut archive = ZipWriter::new(Cursor::new(Vec::new()));
    let options = SimpleFileOptions::default()
        .compression_method(zip::CompressionMethod::Deflated)
        .unix_permissions(0o600);
    archive.start_file("manifest.json", options)?;
    archive.write_all(&manifest_bytes)?;
    for (key, path) in &manifest.assets {
        archive.start_file(path, options)?;
        archive.write_all(&document.assets[key].bytes)?;
    }
    if let Some(source) = &document.source_pdf {
        archive.start_file("source.pdf", options)?;
        archive.write_all(source)?;
    }
    Ok(archive.finish()?.into_inner())
}

fn read_member<R: Read + Seek>(
    archive: &mut ZipArchive<R>,
    name: &str,
    limit: u64,
) -> Result<Vec<u8>> {
    let entry = archive.by_name(name)?;
    if entry.size() > limit {
        return Err(CoreError::Archive(format!(
            "Entry {name} exceeds its size limit"
        )));
    }
    let mut bytes = Vec::new();
    entry.take(limit + 1).read_to_end(&mut bytes)?;
    if bytes.len() as u64 > limit {
        return Err(CoreError::Archive(format!(
            "Entry {name} exceeds its size limit"
        )));
    }
    Ok(bytes)
}

pub fn decode_project(bytes: &[u8]) -> Result<Document> {
    if bytes.len() as u64 > MAX_PROJECT_BYTES {
        return Err(CoreError::Archive(
            "Compressed project exceeds 512 MiB".into(),
        ));
    }
    let mut archive = ZipArchive::new(Cursor::new(bytes))?;
    if archive.len() > MAX_ENTRIES {
        return Err(CoreError::Archive("Too many ZIP entries".into()));
    }
    let mut expanded = 0u64;
    let mut entries = HashSet::new();
    for index in 0..archive.len() {
        let entry = archive.by_index(index)?;
        if !entries.insert(entry.name().to_owned()) {
            return Err(CoreError::Archive("Duplicate ZIP entry".into()));
        }
        expanded = expanded
            .checked_add(entry.size())
            .ok_or_else(|| CoreError::Archive("Expanded size overflow".into()))?;
        if expanded > MAX_PROJECT_BYTES {
            return Err(CoreError::Archive(
                "Expanded project exceeds 512 MiB".into(),
            ));
        }
    }
    let manifest_bytes = read_member(&mut archive, "manifest.json", MAX_MANIFEST_BYTES)?;
    let mut manifest: Manifest = serde_json::from_slice(&manifest_bytes)?;
    if manifest.format != FORMAT {
        return Err(CoreError::Archive(
            "The archive is not an N1cePDF project".into(),
        ));
    }
    if manifest.version != PROJECT_SCHEMA_VERSION {
        return Err(CoreError::UnsupportedVersion(manifest.version));
    }
    if manifest.assets.len() != manifest.document.assets.len() {
        return Err(CoreError::Archive(
            "Image metadata and archive entries disagree".into(),
        ));
    }
    let mut used_paths = HashSet::new();
    for (key, asset) in &mut manifest.document.assets {
        let name = manifest
            .assets
            .get(key)
            .ok_or_else(|| CoreError::Archive(format!("Missing asset payload for {key}")))?;
        if !name.starts_with("assets/")
            || !name.ends_with(".bin")
            || name.contains("..")
            || name.contains('\\')
            || !used_paths.insert(name.clone())
        {
            return Err(CoreError::Archive("Invalid asset entry name".into()));
        }
        let bytes = read_member(&mut archive, name, MAX_PROJECT_BYTES)?;
        Arc::make_mut(asset).bytes = bytes;
    }
    if let Some(source) = &manifest.source_pdf {
        if source != "source.pdf" {
            return Err(CoreError::Archive("Invalid source PDF entry name".into()));
        }
        manifest.document.source_pdf = Some(Arc::new(read_member(
            &mut archive,
            source,
            MAX_PROJECT_BYTES,
        )?));
    }
    manifest.document.validate()?;
    Ok(manifest.document)
}

/// Write beside the target, flush, then atomically replace it. A failed write or
/// persist never removes the existing project. The same helper may save PDF bytes.
pub fn atomic_write(path: impl AsRef<Path>, bytes: &[u8]) -> Result<()> {
    let path = path.as_ref();
    let parent = path
        .parent()
        .filter(|p| !p.as_os_str().is_empty())
        .unwrap_or_else(|| Path::new("."));
    let mut pending = tempfile::NamedTempFile::new_in(parent)?;
    pending.write_all(bytes)?;
    pending.flush()?;
    pending.as_file().sync_all()?;
    pending
        .persist(path)
        .map_err(|error| CoreError::Io(error.error))?;
    #[cfg(unix)]
    if let Ok(directory) = File::open(parent) {
        let _ = directory.sync_all();
    }
    Ok(())
}

pub fn save_project(document: &Document, path: impl AsRef<Path>) -> Result<()> {
    atomic_write(path, &encode_project(document)?)
}

pub fn load_project(path: impl AsRef<Path>) -> Result<Document> {
    let file = File::open(path)?;
    if file.metadata()?.len() > MAX_PROJECT_BYTES {
        return Err(CoreError::Archive("Project exceeds the size limit".into()));
    }
    let mut bytes = Vec::new();
    file.take(MAX_PROJECT_BYTES + 1).read_to_end(&mut bytes)?;
    decode_project(&bytes)
}
