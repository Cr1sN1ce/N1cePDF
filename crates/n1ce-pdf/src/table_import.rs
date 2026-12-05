use n1ce_core::{Document, Inline, Paragraph, Rect, Table, TableCell, TextRun};

const EPS: f32 = 1.5;

#[derive(Clone, Copy)]
struct Rule {
    x: f32,
    y: f32,
    end: f32,
    horizontal: bool,
}

fn coordinates(mut values: Vec<f32>) -> Vec<f32> {
    values.sort_by(f32::total_cmp);
    values.dedup_by(|a, b| (*a - *b).abs() < EPS);
    values
}

fn connected(a: Rule, b: Rule) -> bool {
    let contains = |l: f32, r: f32, x: f32| l - EPS <= x && x <= r + EPS;
    match (a.horizontal, b.horizontal) {
        (true, false) => contains(a.x, a.end, b.x) && contains(b.y, b.end, a.y),
        (false, true) => connected(b, a),
        (true, true) => (a.y - b.y).abs() <= EPS && a.x <= b.end + EPS && b.x <= a.end + EPS,
        (false, false) => (a.x - b.x).abs() <= EPS && a.y <= b.end + EPS && b.y <= a.end + EPS,
    }
}

fn covers(rules: &[Rule], horizontal: bool, axis: f32, start: f32, end: f32) -> bool {
    let mut intervals: Vec<_> = rules
        .iter()
        .filter(|r| {
            r.horizontal == horizontal && ((if horizontal { r.y } else { r.x }) - axis).abs() <= EPS
        })
        .map(|r| (if horizontal { r.x } else { r.y }, r.end))
        .collect();
    intervals.sort_by(|a, b| a.0.total_cmp(&b.0));
    let mut covered = start;
    for (a, b) in intervals {
        if a > covered + EPS {
            break;
        }
        covered = covered.max(b);
    }
    covered >= end - EPS
}

fn root(parents: &mut [usize], mut i: usize) -> usize {
    while parents[i] != i {
        parents[i] = parents[parents[i]];
        i = parents[i];
    }
    i
}

fn union(parents: &mut [usize], a: usize, b: usize) {
    let a = root(parents, a);
    let b = root(parents, b);
    parents[a] = b;
}

pub(crate) fn import_tables(
    document: &mut Document,
    paragraphs: &mut Vec<Paragraph>,
    paths: &[Rect],
) {
    let rules: Vec<_> = paths
        .iter()
        .filter_map(|p| {
            if p.height <= 2.2 && p.width >= 9.0 {
                Some(Rule {
                    x: p.x,
                    y: p.y + p.height / 2.0,
                    end: p.x + p.width,
                    horizontal: true,
                })
            } else if p.width <= 2.2 && p.height >= 9.0 {
                Some(Rule {
                    x: p.x + p.width / 2.0,
                    y: p.y,
                    end: p.y + p.height,
                    horizontal: false,
                })
            } else {
                None
            }
        })
        .collect();
    if rules.len() > 2500 {
        return;
    }
    let mut sets: Vec<_> = (0..rules.len()).collect();
    for (a, rule) in rules.iter().enumerate() {
        for (b, other) in rules[..a].iter().enumerate() {
            if connected(*rule, *other) {
                union(&mut sets, a, b);
            }
        }
    }
    let mut groups = std::collections::BTreeMap::<_, Vec<_>>::new();
    for (i, rule) in rules.into_iter().enumerate() {
        groups.entry(root(&mut sets, i)).or_default().push(rule);
    }
    for rules in groups.values() {
        let xs = coordinates(
            rules
                .iter()
                .filter(|r| !r.horizontal)
                .map(|r| r.x)
                .collect(),
        );
        let ys = coordinates(rules.iter().filter(|r| r.horizontal).map(|r| r.y).collect());

        if !(3..=33).contains(&xs.len())
            || !(3..=129).contains(&ys.len())
            || xs
                .windows(2)
                .chain(ys.windows(2))
                .any(|w| w[1] - w[0] < 6.0)
        {
            continue;
        }
        let (n, m) = (xs.len() - 1, ys.len() - 1);
        if ![xs[0], xs[n]]
            .into_iter()
            .all(|x| covers(rules, false, x, ys[0], ys[m]))
            || ![ys[0], ys[m]]
                .into_iter()
                .all(|y| covers(rules, true, y, xs[0], xs[n]))
        {
            continue;
        }
        let mut slots: Vec<_> = (0..m * n).collect();
        for row in 0..m {
            for col in 0..n {
                let i = row * n + col;
                if col + 1 < n && !covers(rules, false, xs[col + 1], ys[row], ys[row + 1]) {
                    union(&mut slots, i, i + 1);
                }
                if row + 1 < m && !covers(rules, true, ys[row + 1], xs[col], xs[col + 1]) {
                    union(&mut slots, i, i + n);
                }
            }
        }
        let mut cells = std::collections::BTreeMap::<_, Vec<usize>>::new();
        for i in 0..slots.len() {
            cells.entry(root(&mut slots, i)).or_default().push(i);
        }
        let mut regions: Vec<_> = cells
            .values()
            .map(|indices| {
                let r = indices.iter().map(|i| i / n).min().unwrap();
                let c = indices.iter().map(|i| i % n).min().unwrap();
                let rs = indices.iter().map(|i| i / n).max().unwrap() + 1 - r;
                let cs = indices.iter().map(|i| i % n).max().unwrap() + 1 - c;
                (r, c, rs, cs, indices.len())
            })
            .collect();
        regions.sort_unstable();
        if regions.len() < 3 || regions.iter().any(|(_, _, r, c, count)| r * c != *count) {
            continue;
        }
        let mut occupants = vec![Vec::new(); regions.len()];
        let mut affected = Vec::new();
        let mut safe = true;
        for (i, p) in paragraphs.iter().enumerate() {
            let Some(b) = p.source_bounds else {
                continue;
            };
            let (x, y, right, bottom) = (b.x, b.y, b.x + b.width, b.y + b.height);
            if x >= xs[n] - EPS || y >= ys[m] - EPS || right <= xs[0] + EPS || bottom <= ys[0] + EPS
            {
                continue;
            }
            if document.table_for(p.id).is_some() {
                safe = false;
                break;
            }
            let Some(cell) = regions.iter().position(|&(r, c, rs, cs, _)| {
                x >= xs[c] - EPS
                    && y >= ys[r] - EPS
                    && right <= xs[c + cs] + EPS
                    && bottom <= ys[r + rs] + EPS
            }) else {
                safe = false;
                break;
            };
            affected.push(i);
            occupants[cell].push(i);
        }

        if !safe
            || occupants.iter().filter(|c| !c.is_empty()).count() < 3
            || affected.windows(2).any(|i| i[1] != i[0] + 1)
        {
            continue;
        }
        let first = affected[0];
        let last = *affected.last().unwrap();
        let mut table = Table {
            rows: m,
            columns: xs
                .windows(2)
                .map(|w| (w[1] - w[0]) / (xs[n] - xs[0]))
                .collect(),
            cells: Vec::new(),
        };
        let mut replacement = Vec::new();
        for ((row, column, row_span, column_span, _), members) in regions.into_iter().zip(occupants)
        {
            let mut paragraph = members.first().map_or_else(
                || Paragraph::new(document.alloc_id(), ""),
                |i| paragraphs[*i].clone(),
            );
            for i in members.into_iter().skip(1) {
                paragraph.runs.push(Inline::Text(TextRun {
                    text: "\n".into(),
                    style: Default::default(),
                }));
                paragraph.runs.extend(paragraphs[i].runs.iter().cloned());
            }
            table.cells.push(TableCell {
                paragraph: paragraph.id,
                row,
                column,
                row_span,
                column_span,
            });
            replacement.push(paragraph);
        }
        paragraphs.splice(first..=last, replacement);
        document.tables.push(table);
    }
}
