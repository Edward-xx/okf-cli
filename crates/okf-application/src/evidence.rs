//! Optional source disclosure. Every fragment is a slice of one snapshot file.
use crate::{excerpts, RequestControl};
use okf_core::{markdown::Markdown, ByteRange, Document, Result};
use serde_json::{json, Value};
use std::collections::BTreeSet;

const MAX_FRAGMENTS: usize = 12;

pub(crate) struct Evidence {
    pub value: Value,
    pub incomplete: bool,
}

pub(crate) struct Source<'a> {
    pub raw: &'a str,
    pub path: &'a str,
    pub hash: &'a str,
    pub generation: &'a str,
    pub document: &'a Document,
}

fn gaps((start, end): (usize, usize), disclosed: &[(usize, usize)]) -> Vec<(usize, usize)> {
    let mut ranges = disclosed.to_vec();
    ranges.sort_unstable();
    let mut at = start;
    let mut result = vec![];
    for (left, right) in ranges {
        if right <= at || left >= end {
            continue;
        }
        if left > at {
            result.push((at, left.min(end)));
        }
        at = at.max(right).min(end);
    }
    if at < end {
        result.push((at, end));
    }
    result
}

fn contains(location: &ByteRange, disclosed: &[(usize, usize)]) -> bool {
    gaps((location.byte_start, location.byte_end), disclosed).is_empty()
}

pub(crate) fn collect(
    source: Source<'_>,
    primary: &excerpts::Selection,
    query: excerpts::Query<'_>,
    control: &RequestControl,
) -> Result<Evidence> {
    let text_limit: usize = if query.context { 8192 } else { 2048 };
    let primary_range = (primary.start, primary.end);
    let complements = excerpts::complements(
        source.raw,
        source.document.body_start,
        excerpts::Query {
            limit: query.limit.min(1024),
            ..query
        },
        primary_range,
        control,
    )?;
    let mut disclosed = vec![primary_range];
    let mut fragments = vec![];
    let mut used = primary.end - primary.start;
    let mut omitted_body = complements.omitted;
    let mut omitted_sources = 0;
    let fragment = |role: &str, (start, end): (usize, usize)| {
        json!({
            "role":role,"path":source.path,"byte_start":start,"byte_end":end,
            "text":&source.raw[start..end],"content_sha256":source.hash,"generation":source.generation,
        })
    };
    for range in complements.windows {
        control.check()?;
        if range.1 - range.0 > text_limit.saturating_sub(used) {
            omitted_body += 1;
            continue;
        }
        used += range.1 - range.0;
        fragments.push(fragment("body", range));
        disclosed.push(range);
    }

    control.check()?;
    let markdown = Markdown::parse(
        source.raw,
        source.document.body_start,
        source.path,
        Some(&source.document.frontmatter),
    );
    control.check()?;
    let mut visited = BTreeSet::new();
    let mut attempted_definitions = BTreeSet::new();
    let mut unresolved = BTreeSet::new();
    // Closure over references in actually disclosed text. Each label is visited
    // once, so cycles cannot recurse indefinitely or cause duplicate disclosure.
    loop {
        control.check()?;
        let reference = markdown.footnotes.iter().find(|reference| {
            !visited.contains(&reference.label) && contains(&reference.location, &disclosed)
        });
        let Some(reference) = reference else {
            break;
        };
        visited.insert(reference.label.clone());
        let definition = markdown.footnote_definition(&reference.label);
        let Some(definition) = definition else {
            unresolved.insert(reference.label.clone());
            continue;
        };
        if !attempted_definitions
            .insert((definition.location.byte_start, definition.location.byte_end))
        {
            continue;
        }
        let missing = gaps(
            (definition.location.byte_start, definition.location.byte_end),
            &disclosed,
        );
        let bytes: usize = missing.iter().map(|&(start, end)| end - start).sum();
        if bytes > text_limit.saturating_sub(used)
            || fragments.len() + missing.len() > MAX_FRAGMENTS
        {
            omitted_sources += 1;
            continue;
        }
        for range in missing {
            let mut value = fragment("footnote", range);
            value["label"] = json!(reference.label);
            fragments.push(value);
            used += range.1 - range.0;
            disclosed.push(range);
        }
    }
    let sources = okf_core::items(source.document.frontmatter.get("sources"));
    if !sources.is_empty() {
        // YAML aliases, flow mappings and block scalars have no reliable leaf
        // byte map in our parser. Disclose the original whole frontmatter and
        // label that scope explicitly instead of inventing entry offsets.
        let range = (0, source.document.body_start);
        if range.1 > text_limit.saturating_sub(used) || fragments.len() == MAX_FRAGMENTS {
            omitted_sources += 1;
        } else {
            let mut value = fragment("declared_sources", range);
            value["field"] = json!("/sources");
            value["location_scope"] = json!("frontmatter");
            value["referenced_source_ids"] = json!(visited
                .iter()
                .filter(|id| sources
                    .iter()
                    .take(okf_core::markdown::MAX_REFERENCES)
                    .any(|source| source.get("id").and_then(Value::as_str) == Some(id.as_str())))
                .collect::<Vec<_>>());
            fragments.push(value);
            used += range.1;
        }
    }
    let selection_complete =
        primary.sections_complete && primary.candidates_complete && complements.complete;
    let sources_complete = !markdown.truncated
        && markdown.definitions_complete
        && sources.len() <= okf_core::markdown::MAX_REFERENCES
        && unresolved.is_empty()
        && omitted_sources == 0;
    control.check()?;
    Ok(Evidence {
        incomplete: !selection_complete || !sources_complete || omitted_body > 0,
        value: json!({"strategy":"windows-sources-v1","fragments":fragments,
            "text_bytes_limit":text_limit,"text_bytes_used":used,
            "selection_complete":selection_complete,"sources_complete":sources_complete,
            "omitted_body_windows":omitted_body,"omitted_sources":omitted_sources,
            "unresolved_footnotes":unresolved}),
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::{
        sync::{atomic::AtomicBool, Arc},
        time::Duration,
    };

    fn evidence(raw: &str, query: &str) -> (excerpts::Selection, Evidence) {
        let document = Document::parse(raw).unwrap();
        let control =
            RequestControl::new(Duration::from_secs(30), Arc::new(AtomicBool::new(false)));
        let terms = okf_core::lexical::tokens(query);
        let primary = excerpts::select(
            raw,
            document.body_start,
            excerpts::Query {
                terms: &terms,
                lexical: true,
                limit: 512,
                context: false,
            },
            &control,
        )
        .unwrap();
        let evidence = collect(
            Source {
                raw,
                path: "note.md",
                hash: "hash",
                generation: "snapshot",
                document: &document,
            },
            &primary,
            excerpts::Query {
                terms: &terms,
                lexical: true,
                limit: 512,
                context: false,
            },
            &control,
        )
        .unwrap();
        let mut disclosed = vec![(primary.start, primary.end)];
        let mut bytes = primary.end - primary.start;
        for fragment in evidence.value["fragments"].as_array().unwrap() {
            let start = fragment["byte_start"].as_u64().unwrap() as usize;
            let end = fragment["byte_end"].as_u64().unwrap() as usize;
            assert_eq!(fragment["text"], &raw[start..end]);
            assert_eq!(gaps((start, end), &disclosed), vec![(start, end)]);
            assert_eq!(fragment["content_sha256"], "hash");
            assert_eq!(fragment["generation"], "snapshot");
            disclosed.push((start, end));
            bytes += end - start;
        }
        assert_eq!(evidence.value["text_bytes_used"], bytes);
        assert!(bytes <= 2048);
        (primary, evidence)
    }

    #[test]
    fn complementary_sections_and_footnotes_keep_separate_original_ranges() {
        let raw = "\u{feff}---\r\ntype: Note\r\nsources: [{id: n, resource: 'https://example.com/policy'}]\r\n---\r\n# Rule\r\nQuota is 40.[^n]\r\n# Exception\r\nQuota is 20 during recovery.\r\n# Notes\r\n[^n]: Measured per minute.\r\n\r\n    Applies to all clients.\r\n";
        let (_, result) = evidence(raw, "quota");
        let parts = result.value["fragments"].as_array().unwrap();
        assert!(parts.iter().any(
            |p| p["role"] == "body" && p["text"].as_str().unwrap().contains("during recovery")
        ));
        assert!(parts.iter().any(|p| p["role"] == "footnote"
            && p["text"]
                .as_str()
                .unwrap()
                .contains("[^n]: Measured per minute.")));
        assert!(parts.iter().any(|p| p["role"] == "footnote"
            && p["text"]
                .as_str()
                .unwrap()
                .contains("Applies to all clients.")));
        assert!(
            parts
                .iter()
                .any(|p| p["role"] == "declared_sources"
                    && p["referenced_source_ids"] == json!(["n"]))
        );
        assert_eq!(result.value["sources_complete"], true);
    }

    #[test]
    fn referenced_definitions_close_cycles_without_duplicates() {
        let raw = "---\ntype: Note\n---\n# Rule\nQuota applies.[^A]\n# Notes\n[^a]: See [^b].\n\n[^b]: See [^a].\n";
        let (_, result) = evidence(raw, "quota");
        assert_eq!(result.value["sources_complete"], true, "{}", result.value);
        assert_eq!(result.value["fragments"].as_array().unwrap().len(), 2);
    }

    #[test]
    fn missing_notes_are_visible_but_code_and_escaped_markers_are_not_sources() {
        let raw = "---\ntype: Note\n---\nQuota [^missing] `[^code]` \\[^escaped].\n\n```text\n[^fake]\n```\n";
        let (_, result) = evidence(raw, "quota");
        assert_eq!(result.value["unresolved_footnotes"], json!(["missing"]));
        assert_eq!(result.value["sources_complete"], false);
        assert!(result.incomplete);
    }

    #[test]
    fn large_definitions_and_frontmatter_are_omitted_without_truncating_sources() {
        let raw = format!("---\ntype: Note\nsources: [{{resource: 'https://example.com/{}'}}]\n---\n# Rule\nQuota [^long].\n# Notes\n[^long]: {}\n", "x".repeat(3000), "long ".repeat(1000));
        let (_, result) = evidence(&raw, "quota");
        assert_eq!(result.value["omitted_sources"], 2);
        assert_eq!(result.value["sources_complete"], false);
        assert!(result.value["fragments"].as_array().unwrap().is_empty());
    }

    #[test]
    fn gaps_do_not_invent_continuity_or_repeat_disclosed_bytes() {
        assert_eq!(
            gaps((1, 12), &[(0, 3), (5, 7), (10, 15)]),
            vec![(3, 5), (7, 10)]
        );
        assert!(gaps((1, 12), &[(0, 5), (5, 15)]).is_empty());
    }

    #[test]
    fn already_disclosed_definitions_and_unicode_labels_are_not_lost() {
        let raw = "---\ntype: Note\n---\nQuota [^STRASSE].\n\n[^Straße]: measured per minute.\n";
        let (_, result) = evidence(raw, "quota");
        assert_eq!(result.value["sources_complete"], true);
        assert!(result.value["fragments"].as_array().unwrap().is_empty());
        let duplicate =
            "---\ntype: Note\n---\n# Rule\nQuota [^n].\n# Notes\n[^n]: first.\n\n[^N]: second.\n";
        let (_, result) = evidence(duplicate, "quota");
        assert_eq!(result.value["sources_complete"], false);
        assert!(!result.value["unresolved_footnotes"]
            .as_array()
            .unwrap()
            .is_empty());
    }

    #[test]
    fn supplemental_windows_have_a_count_cap_and_preserve_omissions() {
        let raw = format!(
            "---\ntype: Note\n---\n{}",
            (0..8)
                .map(|i| format!("# Section {i}\nQuota condition {i}.\n"))
                .collect::<String>()
        );
        let (_, result) = evidence(&raw, "quota");
        assert_eq!(result.value["fragments"].as_array().unwrap().len(), 2);
        assert!(result.value["omitted_body_windows"].as_u64().unwrap() > 0);
        assert!(result.incomplete);
    }

    #[test]
    fn source_fragment_cap_is_independent_of_text_byte_budget() {
        let references = (0..16).map(|i| format!("[^n{i}] ")).collect::<String>();
        let definitions = (0..16)
            .map(|i| format!("[^n{i}]: note {i}.\n\n"))
            .collect::<String>();
        let raw =
            format!("---\ntype: Note\n---\n# Rule\nQuota {references}\n# Notes\n{definitions}");
        let (_, result) = evidence(&raw, "quota");
        assert_eq!(
            result.value["fragments"].as_array().unwrap().len(),
            MAX_FRAGMENTS
        );
        assert_eq!(result.value["omitted_sources"], 4);
        assert_eq!(result.value["sources_complete"], false);
        assert!(result.value["text_bytes_used"].as_u64().unwrap() < 2048);
    }
}
