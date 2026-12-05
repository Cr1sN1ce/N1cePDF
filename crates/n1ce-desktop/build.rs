use std::{env, fs, path::PathBuf, process::Command};

fn main() {
    if env::var("CARGO_CFG_TARGET_OS").as_deref() != Ok("windows") {
        return;
    }
    let icon = PathBuf::from("../../assets/n1cepdf.ico")
        .canonicalize()
        .unwrap();
    println!("cargo:rerun-if-changed=../../assets/n1cepdf.ico");
    println!("cargo:rerun-if-changed=Cargo.toml");
    println!("cargo:rerun-if-changed=../../Cargo.toml");
    println!("cargo:rerun-if-changed=build.rs");
    let out = PathBuf::from(env::var_os("OUT_DIR").unwrap());
    let version = env!("CARGO_PKG_VERSION");
    let numeric = version.split('-').next().unwrap().replace('.', ",");
    let icon = icon
        .display()
        .to_string()
        .trim_start_matches(r"\\?\")
        .replace('\\', "/");
    let contents = format!(
        r#"#pragma code_page(65001)
1 ICON "{icon}"
1 VERSIONINFO
FILEVERSION {numeric},0
PRODUCTVERSION {numeric},0
FILETYPE 1
BEGIN
 BLOCK "StringFileInfo"
 BEGIN
  BLOCK "040904B0"
  BEGIN
   VALUE "CompanyName", "N1cePDF"
   VALUE "FileDescription", "N1cePDF"
   VALUE "InternalName", "N1cePDF"
   VALUE "OriginalFilename", "N1cePDF.exe"
   VALUE "ProductName", "N1cePDF"
   VALUE "FileVersion", "{version}"
   VALUE "ProductVersion", "{version}"
  END
 END
 BLOCK "VarFileInfo"
 BEGIN
  VALUE "Translation", 0x0409, 1200
 END
END
"#
    );
    let source = out.join("n1cepdf.rc");
    let resource = out.join("n1cepdf.res");
    fs::write(&source, contents).unwrap();
    let sdk = env::var_os("ProgramFiles(x86)")
        .map(PathBuf::from)
        .map(|p| p.join("Windows Kits/10/bin"));
    let compiler = sdk
        .and_then(|dir| {
            let mut candidates: Vec<_> = fs::read_dir(dir)
                .ok()?
                .flatten()
                .map(|e| e.path().join("x64/rc.exe"))
                .filter(|p| p.is_file())
                .collect();
            candidates.sort();
            candidates.pop()
        })
        .unwrap_or_else(|| "rc.exe".into());
    let status = Command::new(compiler)
        .arg("/nologo")
        .arg("/fo")
        .arg(&resource)
        .arg(source)
        .status()
        .expect("Windows SDK resource compiler");
    assert!(status.success(), "Windows resource compilation failed");
    println!("cargo:rustc-link-arg-bin=n1cepdf={}", resource.display());
}
