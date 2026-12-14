//! Deterministic, bounded single-window selection; scores are not entailment.
use crate::RequestControl;
use okf_core::{sections::Sections, Result};
use std::collections::{BTreeMap, BTreeSet};

const MAX_HITS: usize = 16384;
const MAX_WINDOWS: usize = 4096;
const MAX_BOUNDARIES: usize = 16384;

pub(crate) struct Selection {
    pub start: usize,
    pub end: usize,
    pub sections_complete: bool,
    pub candidates_complete: bool,
    pub reason: &'static str,
}

struct Hit {
    start: usize,
    end: usize,
    term: usize,
}

pub(crate) struct Query<'a> {
    pub terms: &'a [String],
    pub lexical: bool,
    pub limit: usize,
    pub context: bool,
}

pub(crate) fn select(
    raw: &str,
    body_start: usize,
    query: Query<'_>,
    control: &RequestControl,
) -> Result<Selection> {
    control.check()?;
    let sections = Sections::parse(raw, body_start);
    control.check()?;
    let (legacy_start, legacy_end) = first_hit(raw, body_start, &query, &sections);
    let (hits, mut complete) = hits(raw, body_start, &query, control)?;
    if hits.is_empty() || !complete {
        let (start, end) = if hits.is_empty() {
            let (_, end) = section_range(&sections, body_start, body_start, raw.len());
            (
                body_start,
                floor_boundary(raw, body_start.saturating_add(query.limit).min(end)),
            )
        } else {
            (legacy_start, legacy_end)
        };
        return Ok(Selection {
            start,
            end,
            sections_complete: sections.complete,
            candidates_complete: complete,
            reason: if hits.is_empty() {
                "no body match; body-start fallback"
            } else {
                "first-hit fallback; query-hit inventory truncated"
            },
        });
    }
    let mut best = (legacy_start, legacy_end);
    let mut best_count = coverage(&hits, best);
    let baseline_count = best_count;
    if best_count
        == hits
            .iter()
            .map(|hit| hit.term)
            .collect::<BTreeSet<_>>()
            .len()
    {
        return Ok(Selection {
            start: best.0,
            end: best.1,
            sections_complete: sections.complete,
            candidates_complete: complete,
            reason: "first-hit window retained; all body query terms covered",
        });
    }
    let mut best_whole = false;
    let mut seen = BTreeSet::from([best]);
    // Paragraph boundaries are blank lines and parsed headings, not raw '#'
    // lines inside fenced code. They describe candidate ranges, not new text.
    let mut boundaries = BTreeSet::from([body_start, raw.len()]);
    boundaries.extend(sections.headings.iter().map(|heading| heading.start));
    let mut offset = body_start;
    for (index, line) in raw[body_start..].split_inclusive('\n').enumerate() {
        if index % 128 == 0 {
            control.check()?;
        }
        if line.trim().is_empty() {
            if boundaries.len() + 2 > MAX_BOUNDARIES {
                complete = false;
                break;
            }
            boundaries.insert(offset);
            boundaries.insert(offset + line.len());
        }
        offset += line.len();
    }
    let boundaries: Vec<_> = boundaries.into_iter().collect();
    for hit in &hits {
        control.check()?;
        let paragraph = boundaries.partition_point(|&start| start <= hit.start) - 1;
        let paragraph_start = boundaries[paragraph];
        let paragraph_end = boundaries[paragraph + 1];
        let (section_start, section_end) =
            section_range(&sections, hit.start, body_start, raw.len());
        for anchor in [paragraph_start, section_start, hit.start] {
            let start = if hit.end.saturating_sub(anchor) > query.limit {
                hit.start
            } else {
                anchor
            };
            let boundary = if anchor == paragraph_start {
                paragraph_end.min(section_end)
            } else {
                section_end
            };
            let end = floor_boundary(raw, start.saturating_add(query.limit).min(boundary));
            let window = (start, end);
            if seen.contains(&window) {
                continue;
            }
            if seen.len() >= MAX_WINDOWS {
                complete = false;
                break;
            }
            seen.insert(window);
            let count = coverage(&hits, window);
            let whole = start == paragraph_start && end >= paragraph_end;
            // Preserve the old window on equal coverage: shorter is not proof
            // of better evidence. Only tie-break among actual improvements.
            if count > best_count
                || (count == best_count
                    && count > baseline_count
                    && (
                        whole,
                        std::cmp::Reverse(end - start),
                        std::cmp::Reverse(start),
                    ) > (
                        best_whole,
                        std::cmp::Reverse(best.1 - best.0),
                        std::cmp::Reverse(best.0),
                    ))
            {
                best = window;
                best_count = count;
                best_whole = whole;
            }
        }
        if seen.len() >= MAX_WINDOWS && !complete {
            break;
        }
    }
    control.check()?;
    Ok(Selection {
        start: best.0,
        end: best.1,
        sections_complete: sections.complete,
        candidates_complete: complete,
        reason: if best_count > baseline_count {
            "single window with greater distinct query-term coverage"
        } else {
            "first-hit window retained; no greater distinct query-term coverage"
        },
    })
}

fn floor_boundary(raw: &str, mut offset: usize) -> usize {
    while !raw.is_char_boundary(offset) {
        offset -= 1;
    }
    offset
}

pub(crate) struct Complements {
    pub windows: Vec<(usize, usize)>,
    pub omitted: usize,
    pub complete: bool,
}

/// Select at most two disjoint query-bearing paragraphs beyond the primary.
/// Same-term paragraphs in another section can contain conditions or exceptions;
/// neither term coverage nor this selection claims semantic support.
pub(crate) fn complements(
    raw: &str,
    body_start: usize,
    query: Query<'_>,
    primary: (usize, usize),
    control: &RequestControl,
) -> Result<Complements> {
    control.check()?;
    let sections = Sections::parse(raw, body_start);
    let (hits, mut complete) = hits(raw, body_start, &query, control)?;
    complete &= sections.complete;
    let mut boundaries = BTreeSet::from([body_start, raw.len()]);
    boundaries.extend(sections.headings.iter().map(|heading| heading.start));
    let mut offset = body_start;
    for (index, line) in raw[body_start..].split_inclusive('\n').enumerate() {
        if index % 128 == 0 {
            control.check()?;
        }
        if line.trim().is_empty() {
            if boundaries.len() + 2 > MAX_BOUNDARIES {
                complete = false;
                break;
            }
            boundaries.insert(offset);
            boundaries.insert(offset + line.len());
        }
        offset += line.len();
    }
    let boundaries: Vec<_> = boundaries.into_iter().collect();
    let mut ranges = BTreeSet::new();
    for hit in &hits {
        control.check()?;
        let paragraph = boundaries.partition_point(|&start| start <= hit.start) - 1;
        let mut start = boundaries[paragraph];
        if hit.end - start > query.limit {
            start = hit.start;
        }
        let (_, section_end) = section_range(&sections, hit.start, body_start, raw.len());
        let end = floor_boundary(
            raw,
            start
                .saturating_add(query.limit)
                .min(boundaries[paragraph + 1])
                .min(section_end),
        );
        if start >= end || (start < primary.1 && end > primary.0) {
            continue;
        }
        if ranges.len() == MAX_WINDOWS && !ranges.contains(&(start, end)) {
            complete = false;
            break;
        }
        ranges.insert((start, end));
    }
    let term_set = |(start, end)| {
        let first = hits.partition_point(|hit| hit.start < start);
        hits[first..]
            .iter()
            .take_while(|hit| hit.start < end)
            .filter(|hit| hit.end <= end)
            .map(|hit| hit.term)
            .collect::<BTreeSet<_>>()
    };
    let mut covered = term_set(primary);
    let mut candidates: Vec<_> = ranges
        .into_iter()
        .map(|range| (range, term_set(range)))
        .filter(|(_, terms)| !terms.is_empty())
        .collect();
    let mut texts = BTreeSet::from([raw[primary.0..primary.1].trim()]);
    let mut windows = vec![];
    for _ in 0..2 {
        control.check()?;
        candidates.retain(|&((start, end), _)| !texts.contains(raw[start..end].trim()));
        let next = candidates
            .iter()
            .enumerate()
            .max_by_key(|(_, ((start, end), terms))| {
                (
                    terms.difference(&covered).count(),
                    terms.len(),
                    std::cmp::Reverse(end - start),
                    std::cmp::Reverse(*start),
                )
            })
            .map(|(index, _)| index);
        let Some(next) = next else {
            break;
        };
        let (range, terms) = candidates.remove(next);
        covered.extend(terms);
        texts.insert(raw[range.0..range.1].trim());
        windows.push(range);
        candidates.retain(|&((start, end), _)| !(start < range.1 && end > range.0));
    }
    candidates.retain(|&((start, end), _)| !texts.contains(raw[start..end].trim()));
    Ok(Complements {
        windows,
        omitted: candidates.len(),
        complete,
    })
}

fn section_range(sections: &Sections, hit: usize, body_start: usize, end: usize) -> (usize, usize) {
    sections.containing(hit).map_or_else(
        || {
            (
                body_start,
                sections
                    .headings
                    .first()
                    .map_or(end, |heading| heading.start),
            )
        },
        |heading| (heading.start, heading.end),
    )
}

fn coverage(hits: &[Hit], (start, end): (usize, usize)) -> usize {
    let first = hits.partition_point(|hit| hit.start < start);
    hits[first..]
        .iter()
        .take_while(|hit| hit.start < end)
        .filter(|hit| hit.end <= end)
        .map(|hit| hit.term)
        .collect::<BTreeSet<_>>()
        .len()
}

fn hits(
    raw: &str,
    body_start: usize,
    query: &Query<'_>,
    control: &RequestControl,
) -> Result<(Vec<Hit>, bool)> {
    let lookup: BTreeMap<_, _> = query
        .terms
        .iter()
        .map(String::as_str)
        .collect::<BTreeSet<_>>()
        .into_iter()
        .enumerate()
        .map(|(index, term)| (term, index))
        .collect();
    let mut hits = vec![];
    let mut complete = true;
    if query.lexical {
        let mut visited = 0;
        complete = okf_core::lexical::visit_tokens(&raw[body_start..], |token, range| {
            visited += 1;
            if visited % 128 == 0 && control.check().is_err() {
                return false;
            }
            if let Some(&term) = lookup.get(token) {
                if hits.len() == MAX_HITS {
                    return false;
                }
                hits.push(Hit {
                    start: body_start + range.start,
                    end: body_start + range.end,
                    term,
                });
            }
            true
        });
    } else {
        // Map lowercase expansion back to original bytes, including matches
        // inside U+0130's i + combining-dot normalized representation.
        let mut lower = String::new();
        let mut positions = vec![];
        for (index, (offset, ch)) in raw[body_start..].char_indices().enumerate() {
            if index % 128 == 0 {
                control.check()?;
            }
            positions.push((lower.len(), body_start + offset));
            lower.extend(ch.to_lowercase());
        }
        positions.push((lower.len(), raw.len()));
        'terms: for (token, term) in lookup {
            control.check()?;
            for (start, matched) in lower.match_indices(token) {
                if hits.len() == MAX_HITS {
                    complete = false;
                    break 'terms;
                }
                if hits.len() % 128 == 0 {
                    control.check()?;
                }
                let first = positions.partition_point(|&(normalized, _)| normalized <= start) - 1;
                let last = positions
                    .partition_point(|&(normalized, _)| normalized < start + matched.len());
                hits.push(Hit {
                    start: positions[first].1,
                    end: positions[last].1,
                    term,
                });
            }
        }
    }
    control.check()?;
    hits.sort_by_key(|hit| (hit.start, hit.end, hit.term));
    Ok((hits, complete))
}

fn first_hit(
    raw: &str,
    body_start: usize,
    query: &Query<'_>,
    sections: &Sections,
) -> (usize, usize) {
    let mut offset = body_start;
    let mut hit = None;
    for line in raw[body_start..].split_inclusive('\n') {
        let lower = line.to_lowercase();
        if let Some(normalized) = query.terms.iter().filter_map(|term| lower.find(term)).min() {
            let mut consumed = 0;
            let original = line
                .char_indices()
                .find_map(|(index, ch)| {
                    let width = ch.to_lowercase().map(char::len_utf8).sum::<usize>();
                    let contains = normalized < consumed + width;
                    consumed += width;
                    contains.then_some(index)
                })
                .unwrap_or(0);
            let heading = sections
                .containing(offset + original)
                .map_or(body_start, |heading| heading.start);
            hit = Some((
                if query.context { heading } else { offset },
                offset + original,
            ));
            break;
        }
        offset += line.len();
    }
    let (mut start, hit) = hit.unwrap_or((body_start, body_start));
    if hit - start >= query.limit {
        start = hit;
    }
    let (_, section_end) = section_range(sections, hit, body_start, raw.len());
    (
        start,
        floor_boundary(raw, start.saturating_add(query.limit).min(section_end)),
    )
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::{
        sync::{atomic::AtomicBool, Arc},
        time::Duration,
    };

    fn control() -> RequestControl {
        RequestControl::new(Duration::from_secs(30), Arc::new(AtomicBool::new(false)))
    }

    fn choose(raw: &str, terms: &[&str], lexical: bool, context: bool, limit: usize) -> Selection {
        select(
            raw,
            0,
            Query {
                terms: &terms
                    .iter()
                    .flat_map(|term| {
                        if lexical {
                            okf_core::lexical::tokens(term)
                        } else {
                            vec![(*term).to_owned()]
                        }
                    })
                    .collect::<Vec<_>>(),
                lexical,
                context,
                limit,
            },
            &control(),
        )
        .unwrap()
    }

    #[test]
    fn later_complementary_terms_beat_repetition() {
        let raw = "# Overview\nRecovery recovery recovery.\n# Procedure\nRecovery requires rotating credentials before retrying.\n# Other\nUnrelated material.\n";
        for lexical in [false, true] {
            for context in [false, true] {
                let selected = choose(raw, &["recovery", "credentials"], lexical, context, 128);
                let text = &raw[selected.start..selected.end];
                assert!(text.contains("rotating credentials"));
                assert!(!text.contains("Unrelated"));
                assert!(selected.reason.contains("greater"));
            }
        }
    }

    #[test]
    fn equal_coverage_retains_code_and_its_context() {
        let raw = "# Example\n```python\n# not a heading\nretry_budget = 3\n```\n# Explanation\nUse retry_budget to cap attempts.\n";
        for lexical in [false, true] {
            let selected = choose(raw, &["retry_budget"], lexical, true, 512);
            let text = &raw[selected.start..selected.end];
            assert!(text.contains("retry_budget = 3"));
            assert!(!text.contains("Explanation"));
        }
    }

    #[test]
    fn metadata_only_and_substring_false_hits_use_body_start() {
        let raw = "---\ntype: Note\ntitle: auth\n---\n# Intro\nGeneral information.\n# Other\nThe author writes here.\n";
        let body = raw.find("# Intro").unwrap();
        let selected = select(
            raw,
            body,
            Query {
                terms: &["auth".into()],
                lexical: true,
                context: false,
                limit: 512,
            },
            &control(),
        )
        .unwrap();
        assert_eq!(selected.start, body);
        assert!(!raw[selected.start..selected.end].contains("author"));
        assert!(selected.reason.contains("no body match"));
    }

    #[test]
    fn long_unicode_lines_keep_matches_and_original_offsets() {
        let raw = format!("# Heading\n{}İ认证 executor.resource 🙂", "前".repeat(1000));
        for lexical in [false, true] {
            for context in [false, true] {
                let selected = choose(&raw, &["认证", "executor"], lexical, context, 128);
                assert!(raw[selected.start..selected.end].contains("认证"));
                assert!(selected.end - selected.start <= 128);
            }
        }
        let selected = choose(&raw, &["i\u{307}"], false, false, 128);
        assert!(raw[selected.start..selected.end].starts_with('İ'));
    }

    #[test]
    fn oversized_paragraph_can_disclose_late_chinese_evidence() {
        let raw = format!(
            "认证失败。{}\n\n认证失败时刷新令牌并检查凭据。\n",
            "背景说明。".repeat(1000)
        );
        let terms = okf_core::lexical::tokens("认证失败刷新令牌凭据");
        let selected = select(
            &raw,
            0,
            Query {
                terms: &terms,
                lexical: true,
                context: true,
                limit: 512,
            },
            &control(),
        )
        .unwrap();
        assert!(raw[selected.start..selected.end].contains("刷新令牌并检查凭据"));
    }

    #[test]
    fn clipped_tokens_do_not_inflate_coverage() {
        let hits = vec![
            Hit {
                start: 0,
                end: 6,
                term: 0,
            },
            Hit {
                start: 10,
                end: 14,
                term: 1,
            },
        ];
        assert_eq!(coverage(&hits, (0, 4)), 0);
        assert_eq!(coverage(&hits, (1, 14)), 1);
        assert_eq!(coverage(&hits, (0, 14)), 2);
    }

    #[test]
    fn candidate_limits_are_explicit_and_keep_valid_windows() {
        for raw in [
            "alpha ".repeat(MAX_HITS + 1),
            format!("{}beta", "alpha\n\n".repeat(MAX_WINDOWS + 1)),
            format!("alpha\n{}beta", "\n".repeat(MAX_BOUNDARIES + 1)),
        ] {
            let selected = choose(&raw, &["alpha", "beta"], true, false, 128);
            assert!(!selected.candidates_complete);
            assert!(raw[selected.start..selected.end].contains("alpha"));
            assert!(selected.end - selected.start <= 128);
        }
    }

    #[test]
    fn cancellation_and_expired_deadline_are_reported() {
        for (duration, cancelled, code) in [
            (Duration::from_secs(30), true, "CANCELLED"),
            (Duration::ZERO, false, "DEADLINE_EXCEEDED"),
        ] {
            let control = RequestControl::new(duration, Arc::new(AtomicBool::new(cancelled)));
            let result = select(
                "alpha",
                0,
                Query {
                    terms: &["alpha".into()],
                    lexical: true,
                    context: false,
                    limit: 512,
                },
                &control,
            );
            assert_eq!(result.err().unwrap().code, code);
        }
    }
}
