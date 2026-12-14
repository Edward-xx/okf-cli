//! Explicit outgoing one-hop expansion, separate from ranked retrieval.
use crate::{App, Index, ReadOptions, Response};
use chrono::{DateTime, Utc};
use okf_core::{Error, Result};
use serde_json::{json, Value};
use std::collections::BTreeSet;

const ROOTS: usize = 3;
const NODES: usize = 6;
const EDGES_PER_ROOT: usize = 8;
const INVENTORY_DOCUMENTS: usize = 3000;
const INVENTORY_BYTES: usize = 8 * 1024 * 1024;
const OUTPUT_BYTES: usize = 4096;

impl App<'_> {
    pub(crate) fn expand_relations(
        &self,
        response: &mut Response,
        options: &ReadOptions,
        evaluated_at: DateTime<Utc>,
        index: &dyn Index,
    ) -> Result<()> {
        let roots = response.data["items"]
            .as_array()
            .cloned()
            .unwrap_or_default();
        let original_used = response.budget["content_bytes_used"].as_u64().unwrap_or(0) as usize;
        let byte_limit = OUTPUT_BYTES.min(options.budget.saturating_sub(original_used));
        let mut used = 0;
        let mut inventory_documents = 0;
        let mut inventory_bytes = 0;
        let mut roots_checked = 0;
        let mut checked_roots = BTreeSet::new();
        let mut edges_scanned = 0;
        let mut omitted = 0;
        let mut unresolved = 0;
        let mut complete = roots.len() <= ROOTS;
        let mut related = vec![];
        let mut seen: BTreeSet<String> = roots
            .iter()
            .filter_map(|r| r["ref"].as_str().map(str::to_owned))
            .collect();
        for root in roots.iter().take(ROOTS) {
            let reference = root["ref"].as_str().unwrap();
            let (name, id) = reference
                .strip_prefix('@')
                .unwrap()
                .split_once('/')
                .unwrap();
            let path = format!("{id}.md");
            if byte_limit == 0 || related.len() == NODES {
                complete = false;
                break;
            }
            let expansion = (|| -> Result<_> {
                self.control.check()?;
                let binding = self.binding(name)?;
                let stats = index.stats(&binding.index_key())?.ok_or_else(|| {
                    Error::new("INDEX_MISSING", "run sync for this bundle first", 3)
                })?;
                if root["generation"] != stats.generation {
                    return Err(Error::new(
                        "INDEX_CHANGED",
                        "index changed during relation expansion; repeat context",
                        6,
                    ));
                }
                if stats.documents > INVENTORY_DOCUMENTS - inventory_documents
                    || stats.bytes > INVENTORY_BYTES - inventory_bytes
                {
                    return Err(Error::new(
                        "RELATION_LIMIT",
                        "relationship inventory budget reached; use neighbors for this root",
                        7,
                    ));
                }
                let snapshot = index.load(&binding.index_key())?.ok_or_else(|| {
                    Error::new("INDEX_MISSING", "run sync for this bundle first", 3)
                })?;
                if snapshot.generation != stats.generation {
                    return Err(Error::new(
                        "INDEX_CHANGED",
                        "index changed during relation expansion; repeat context",
                        6,
                    ));
                }
                let bytes: usize = snapshot.documents.iter().map(|d| d.raw.len()).sum();
                if snapshot.documents.len() != stats.documents || bytes != stats.bytes {
                    return Err(Error::new(
                        "INDEX_CORRUPT",
                        "snapshot inventory differs from statistics",
                        5,
                    ));
                }
                inventory_documents += snapshot.documents.len();
                inventory_bytes += bytes;
                let neighbors = self.snapshot_neighbors(
                    (reference, &path),
                    "outgoing",
                    &ReadOptions {
                        limit: EDGES_PER_ROOT,
                        budget: 32768,
                        max_scan: 1,
                        cursor: None,
                    },
                    &binding,
                    &snapshot,
                    true,
                )?;
                Ok((binding, snapshot, neighbors))
            })();
            let (binding, snapshot, neighbors) = match expansion {
                Ok(value) => value,
                Err(error) => {
                    response.issue(&error, reference);
                    complete = false;
                    response.next.push(json!({"operation":"neighbors","target":reference,"direction":"outgoing","reason":"relation expansion incomplete; inspect returned generation before reading"}));
                    continue;
                }
            };
            roots_checked += 1;
            checked_roots.insert(reference.to_owned());
            edges_scanned += neighbors.data["items"].as_array().unwrap().len();
            if neighbors.status != "ok" {
                complete = false;
            }
            let unresolved_here = neighbors
                .diagnostics
                .iter()
                .filter(|d| {
                    matches!(
                        d.code.as_str(),
                        "NON_CONCEPT_TARGET" | "INVALID_SUPERSESSION_TARGET"
                    )
                })
                .count();
            unresolved += unresolved_here;
            if neighbors.status != "ok" || unresolved_here > 0 {
                complete = false;
                response.next.push(json!({"operation":"neighbors","target":reference,"direction":"outgoing","reason":"root references were truncated or unresolved; compare returned generation with the direct result"}));
            }
            response.diagnostics.extend(neighbors.diagnostics);
            for edge in neighbors.data["items"].as_array().unwrap() {
                let target = edge["to"].as_str().unwrap();
                let target_path = target.strip_prefix(&format!("@{name}/")).unwrap();
                let target_ref = format!(
                    "@{name}/{}",
                    target_path.strip_suffix(".md").unwrap_or(target_path)
                );
                // Cycles/self edges and shared targets never recursively expand.
                if seen.contains(&target_ref) {
                    continue;
                }
                if related.len() >= NODES {
                    omitted += 1;
                    complete = false;
                    continue;
                }
                if let Err(error) = self.control.check() {
                    response.issue(&error, reference);
                    complete = false;
                    break;
                }
                let document = snapshot
                    .documents
                    .iter()
                    .find(|d| d.path == target_path)
                    .ok_or_else(|| {
                        Error::new("INDEX_CORRUPT", "relation target absent from snapshot", 5)
                    })?;
                let parsed = okf_core::Document::parse(&document.raw)?;
                let card = parsed.card(
                    target_path.strip_suffix(".md").unwrap_or(target_path),
                    evaluated_at,
                );
                let start = parsed.body_start;
                let end = okf_core::prefix_end(&document.raw, start, 512)?;
                let mut item = serde_json::to_value(card).map_err(Error::io)?;
                item["ref"] = json!(target_ref);
                item["bundle_id"] = json!(binding.id);
                item["generation"] = json!(snapshot.generation);
                item["upstream_revision"] = json!(snapshot.upstream_revision);
                item["content_sha256"] = json!(document.hash);
                item["expansion_reason"] =
                    json!("explicit outgoing reference; no support or conflict inference");
                item["root"] = json!(reference);
                item["relation"] = edge.clone();
                item["snippet"] = json!({"path":target_path,"byte_start":start,"byte_end":end,"text":&document.raw[start..end]});
                item["excerpt_complete"] = json!(end == document.raw.len());
                let bytes = serde_json::to_vec(&item).map_err(Error::io)?.len();
                if bytes > byte_limit.saturating_sub(used) {
                    omitted += 1;
                    complete = false;
                    response.next.push(json!({"operation":"read","target":target_ref,"indexed":true,"generation":snapshot.generation}));
                    continue;
                }
                used += bytes;
                seen.insert(target_ref.clone());
                response.next.push(json!({"operation":"read","target":target_ref,"indexed":true,"generation":snapshot.generation}));
                related.push(item);
            }
        }
        if !complete {
            response.partial("RELATION_LIMIT", "one-hop context is incomplete; use neighbors and indexed read for remaining context");
            for root in &roots {
                let reference = root["ref"].as_str().unwrap();
                if !checked_roots.contains(reference)
                    && !response
                        .next
                        .iter()
                        .any(|n| n["operation"] == "neighbors" && n["target"] == reference)
                {
                    response.next.push(json!({"operation":"neighbors","target":reference,"direction":"outgoing","reason":"root was not expanded; compare returned generation with the direct result"}));
                }
            }
        }
        response.data["related_items"] = Value::Array(related);
        response.data["relation_expansion"] = json!({"strategy":"outgoing-one-hop-v1","scope":"returned_page_roots_within_each_bundle","complete":complete,
            "roots_available":roots.len(),"roots_checked":roots_checked,"root_limit":ROOTS,"node_limit":NODES,"edges_per_root_limit":EDGES_PER_ROOT,
            "known_omitted_targets":omitted,"inventory_documents_limit":INVENTORY_DOCUMENTS,"inventory_bytes_limit":INVENTORY_BYTES,
            "inventory_documents_loaded":inventory_documents,"inventory_bytes_loaded":inventory_bytes,"edges_returned":edges_scanned,"unresolved_targets":unresolved,
            "content_bytes_limit":byte_limit,"content_bytes_used":used,"follows_incoming":false,"follows_cross_bundle":false});
        response.budget["content_bytes_used"] = json!(original_used + used);
        response.budget["relation_content_bytes_used"] = json!(used);
        Ok(())
    }
}
