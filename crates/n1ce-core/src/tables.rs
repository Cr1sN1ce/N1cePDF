use crate::{CoreError, Document, Inline, Paragraph, Position, Result, TextRun};
use serde::{Deserialize, Serialize};
use std::collections::{HashMap, HashSet};

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct TableCell {
    pub paragraph: u64,
    pub row: usize,
    pub column: usize,
    pub row_span: usize,
    pub column_span: usize,
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct Table {
    pub columns: Vec<f32>,
    pub rows: usize,
    pub cells: Vec<TableCell>,
}

fn invalid() -> CoreError {
    CoreError::InvalidDocument("Invalid table structure or selection".into())
}

#[derive(Clone, Copy)]
pub enum TableAxis {
    Row,
    Column,
}

#[derive(Clone, Copy)]
pub enum TableEdit {
    InsertAfter,
    Delete,
}

impl Document {
    pub(crate) fn validate_tables(&self) -> Result<()> {
        if self.tables.is_empty() {
            return Ok(());
        }
        let indexes: HashMap<_, _> = self
            .paragraphs
            .iter()
            .enumerate()
            .map(|(i, p)| (p.id, i))
            .collect();
        let mut used = HashSet::new();
        for table in &self.tables {
            let n = table.columns.len();
            if n == 0
                || n > 64
                || table.rows == 0
                || table.rows > 4096
                || table
                    .columns
                    .iter()
                    .any(|w| !w.is_finite() || *w <= 0.0 || *w > 1.0)
                || (table.columns.iter().sum::<f32>() - 1.0).abs() > 0.001
            {
                return Err(invalid());
            }
            let mut slots = vec![false; table.rows * n];
            let mut previous = None;
            let mut previous_cell = None;
            for cell in &table.cells {
                let index = *indexes.get(&cell.paragraph).ok_or_else(invalid)?;
                if !used.insert(cell.paragraph)
                    || previous.is_some_and(|p| index != p + 1)
                    || previous_cell.is_some_and(|p| (cell.row, cell.column) <= p)
                    || cell.row_span == 0
                    || cell.column_span == 0
                    || cell.row >= table.rows
                    || cell.column >= n
                    || cell.row_span > table.rows - cell.row
                    || cell.column_span > n - cell.column
                {
                    return Err(invalid());
                }
                for r in cell.row..cell.row + cell.row_span {
                    for c in cell.column..cell.column + cell.column_span {
                        if std::mem::replace(&mut slots[r * n + c], true) {
                            return Err(invalid());
                        }
                    }
                }
                previous = Some(index);
                previous_cell = Some((cell.row, cell.column));
            }
            if !slots.iter().all(|v| *v) {
                return Err(invalid());
            }
        }
        Ok(())
    }

    pub fn table_for(&self, paragraph: u64) -> Option<&Table> {
        self.tables
            .iter()
            .find(|t| t.cells.iter().any(|c| c.paragraph == paragraph))
    }

    pub fn insert_table(&mut self, at: Position, rows: usize, columns: usize) -> Result<Position> {
        let index = self.validate_position(at)?;
        if self.table_for(at.paragraph).is_some()
            || !(1..=64).contains(&rows)
            || !(1..=16).contains(&columns)
        {
            return Err(invalid());
        }
        let mut cells = Vec::new();
        let mut paragraphs = Vec::new();
        for row in 0..rows {
            for column in 0..columns {
                let id = self.alloc_id();
                cells.push(TableCell {
                    paragraph: id,
                    row,
                    column,
                    row_span: 1,
                    column_span: 1,
                });
                paragraphs.push(Paragraph::new(id, ""));
            }
        }
        let position = Position {
            paragraph: cells[0].paragraph,
            offset: 0,
        };
        self.paragraphs.splice(index + 1..index + 1, paragraphs);
        self.tables.push(Table {
            rows,
            columns: vec![1.0 / columns as f32; columns],
            cells,
        });
        Ok(position)
    }

    pub fn merge_table_cells(&mut self, first: u64, last: u64) -> Result<Position> {
        let t = self
            .tables
            .iter()
            .position(|t| t.cells.iter().any(|c| c.paragraph == first))
            .ok_or_else(invalid)?;
        let table = &self.tables[t];
        let a = table
            .cells
            .iter()
            .find(|c| c.paragraph == first)
            .ok_or_else(invalid)?;
        let b = table
            .cells
            .iter()
            .find(|c| c.paragraph == last)
            .ok_or_else(invalid)?;
        let top = a.row.min(b.row);
        let left = a.column.min(b.column);
        let bottom = (a.row + a.row_span).max(b.row + b.row_span);
        let right = (a.column + a.column_span).max(b.column + b.column_span);
        let mut merged = Vec::new();
        for cell in &table.cells {
            if cell.row < bottom
                && cell.row + cell.row_span > top
                && cell.column < right
                && cell.column + cell.column_span > left
            {
                if cell.row < top
                    || cell.column < left
                    || cell.row + cell.row_span > bottom
                    || cell.column + cell.column_span > right
                {
                    return Err(invalid());
                }
                merged.push(cell.paragraph);
            }
        }
        if merged.len() < 2 {
            return Err(invalid());
        }
        let mut runs = Vec::new();
        for id in &merged {
            let p = self.paragraph(*id).ok_or_else(invalid)?;
            if p.runs.is_empty() {
                continue;
            }
            if !runs.is_empty() {
                runs.push(Inline::Text(TextRun {
                    text: "\n".into(),
                    style: Default::default(),
                }));
            }
            runs.extend(p.runs.iter().cloned());
        }
        let keep = merged[0];
        self.paragraph_mut(keep).ok_or_else(invalid)?.runs = runs;
        let removed: HashSet<_> = merged.into_iter().skip(1).collect();
        self.paragraphs.retain(|p| !removed.contains(&p.id));
        let table = &mut self.tables[t];
        table.cells.retain(|c| !removed.contains(&c.paragraph));
        let cell = table
            .cells
            .iter_mut()
            .find(|c| c.paragraph == keep)
            .ok_or_else(invalid)?;
        cell.row_span = bottom - top;
        cell.column_span = right - left;
        Ok(Position {
            paragraph: keep,
            offset: 0,
        })
    }

    pub fn split_table_cell(&mut self, paragraph: u64) -> Result<Position> {
        let table_index = self
            .tables
            .iter()
            .position(|t| t.cells.iter().any(|c| c.paragraph == paragraph))
            .ok_or_else(invalid)?;
        let mut table = self.tables[table_index].clone();
        let start = self.validate_position(Position {
            paragraph: table.cells[0].paragraph,
            offset: 0,
        })?;
        let count = table.cells.len();
        let mut paragraphs: HashMap<_, _> = self.paragraphs[start..start + count]
            .iter()
            .map(|p| (p.id, p.clone()))
            .collect();
        let cell = table
            .cells
            .iter_mut()
            .find(|c| c.paragraph == paragraph)
            .ok_or_else(invalid)?;
        let original = cell.clone();
        if cell.row_span == 1 && cell.column_span == 1 {
            return Err(invalid());
        }
        cell.row_span = 1;
        cell.column_span = 1;
        for row in original.row..original.row + original.row_span {
            for column in original.column..original.column + original.column_span {
                if (row, column) == (original.row, original.column) {
                    continue;
                }
                let id = self.alloc_id();
                paragraphs.insert(id, Paragraph::new(id, ""));
                table.cells.push(TableCell {
                    paragraph: id,
                    row,
                    column,
                    row_span: 1,
                    column_span: 1,
                });
            }
        }
        table.cells.sort_by_key(|c| (c.row, c.column));
        self.paragraphs.splice(
            start..start + count,
            table
                .cells
                .iter()
                .map(|c| paragraphs.remove(&c.paragraph).expect("cell paragraph")),
        );
        self.tables[table_index] = table;
        Ok(Position {
            paragraph,
            offset: 0,
        })
    }
}

impl Document {
    pub fn edit_table_axis(
        &mut self,
        paragraph: u64,
        axis: TableAxis,
        edit: TableEdit,
    ) -> Result<Position> {
        let t = self
            .tables
            .iter()
            .position(|t| t.cells.iter().any(|c| c.paragraph == paragraph))
            .ok_or_else(invalid)?;
        let mut table = self.tables[t].clone();
        let selected = table
            .cells
            .iter()
            .find(|c| c.paragraph == paragraph)
            .ok_or_else(invalid)?;
        let (index, span, length, limit) = match axis {
            TableAxis::Row => (selected.row, selected.row_span, table.rows, 4096),
            TableAxis::Column => (
                selected.column,
                selected.column_span,
                table.columns.len(),
                64,
            ),
        };
        let inserting = matches!(edit, TableEdit::InsertAfter);
        if (inserting && length >= limit) || (!inserting && length <= 1) {
            return Err(invalid());
        }
        let boundary = if inserting { index + span } else { index };
        let start = self.validate_position(Position {
            paragraph: table.cells[0].paragraph,
            offset: 0,
        })?;
        let old_len = table.cells.len();
        let mut paragraphs: HashMap<_, _> = self.paragraphs[start..start + old_len]
            .iter()
            .map(|p| (p.id, p.clone()))
            .collect();
        table.cells.retain_mut(|c| {
            let (origin, extent) = match axis {
                TableAxis::Row => (&mut c.row, &mut c.row_span),
                TableAxis::Column => (&mut c.column, &mut c.column_span),
            };
            if inserting {
                if *origin >= boundary {
                    *origin += 1;
                } else if *origin + *extent > boundary {
                    *extent += 1;
                }
            } else if *origin > boundary {
                *origin -= 1;
            } else if *origin + *extent > boundary {
                if *extent == 1 {
                    return false;
                }
                *extent -= 1;
            }
            true
        });
        match axis {
            TableAxis::Row => table.rows = if inserting { length + 1 } else { length - 1 },
            TableAxis::Column => {
                if inserting {
                    let w = table.columns[index];
                    table.columns.insert(boundary, w);
                } else {
                    table.columns.remove(index);
                }
                let sum: f32 = table.columns.iter().sum();
                for w in &mut table.columns {
                    *w /= sum;
                }
            }
        }
        if inserting {
            let count = match axis {
                TableAxis::Row => table.columns.len(),
                TableAxis::Column => table.rows,
            };
            let mut covered = vec![false; count];
            for cell in &table.cells {
                let (a, n, b, m) = match axis {
                    TableAxis::Row => (cell.row, cell.row_span, cell.column, cell.column_span),
                    TableAxis::Column => (cell.column, cell.column_span, cell.row, cell.row_span),
                };
                if (a..a + n).contains(&boundary) {
                    covered[b..b + m].fill(true);
                }
            }
            for (other, _) in covered.iter().enumerate().filter(|(_, used)| !**used) {
                let (row, column) = match axis {
                    TableAxis::Row => (boundary, other),
                    TableAxis::Column => (other, boundary),
                };
                let id = self.alloc_id();
                paragraphs.insert(id, Paragraph::new(id, ""));
                table.cells.push(TableCell {
                    paragraph: id,
                    row,
                    column,
                    row_span: 1,
                    column_span: 1,
                });
            }
        }
        table.cells.sort_by_key(|c| (c.row, c.column));
        let next = table
            .cells
            .iter()
            .find(|c| c.paragraph == paragraph)
            .unwrap_or(&table.cells[0])
            .paragraph;
        self.paragraphs.splice(
            start..start + old_len,
            table
                .cells
                .iter()
                .map(|c| paragraphs.remove(&c.paragraph).expect("validated cell")),
        );
        self.tables[t] = table;
        Ok(Position {
            paragraph: next,
            offset: 0,
        })
    }
}
