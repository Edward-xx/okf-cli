//! Deterministic topic policy. Evidence sufficiency remains the caller's decision.
use crate::{App, Index, ReadOptions, Response, SearchFilter};
use okf_core::{Diagnostic, Result};
use serde_json::{json, Value};

const VERSION: &str = "topic-v1";

impl App<'_> {
    pub fn topic_search(
        &self,
        query: &str,
        bundles: &[String],
        options: &ReadOptions,
        index: &dyn Index,
        filter: &SearchFilter,
    ) -> Result<Response> {
        let mut policy = filter.clone();
        policy.topic_strategy = Some(VERSION);
        policy.lexical = true;
        policy.lexical_index = true;
        policy.evidence = true;
        let mut response = match self
            .indexed_search_bundles_filtered(query, bundles, options, index, false, &policy)
        {
            Ok(response) => response,
            Err(error) if error.code == "REVISION_CHANGED" => {
                let mut response = Response::new(
                    "search",
                    json!({"query":query,"items":[],"error":{"code":error.code,"message":error.message}}),
                );
                response.status = "error".into();
                response.exit_code = error.exit_code;
                response
                    .diagnostics
                    .push(Diagnostic::new(&error.code, &error.message, None));
                response.next.push(json!({"operation":"search","query":query,"bundles":bundles,"strategy":"auto","filters":applied_filters(filter),"restart":true,"reason":"revision changed; discard the previous cursor and do not combine snapshots"}));
                response
            }
            Err(error) => return Err(error),
        };
        let complete = response
            .data
            .as_object_mut()
            .and_then(|data| data.remove("coverage_complete"))
            == Some(json!(true));
        if response.data.get("retrieval_strategy").is_some() {
            response.data["retrieval_strategy"] = json!(VERSION);
        }
        let codes: Vec<_> = response
            .diagnostics
            .iter()
            .map(|d| d.code.clone())
            .collect();
        // Missing or unreadable indexes need repair/navigation, not a larger scan.
        if !codes.iter().any(|code| {
            matches!(
                code.as_str(),
                "SCAN_LIMIT" | "CANDIDATE_LIMIT" | "REVISION_CHANGED"
            )
        }) {
            response
                .next
                .retain(|next| !(next["operation"] == "search" && next["restart"] == true));
        }
        let mut conditions = codes.clone();
        conditions.sort();
        conditions.dedup();
        let empty = response.page["total"] == json!(0);
        if complete && empty {
            conditions.push("NO_MATCHES_IN_SCOPE".into());
            response.next.push(json!({"operation":"reformulate","reason":"use discovered terms, split requirements or browse; lexical zero matches do not establish semantic absence"}));
            for name in bundles {
                response
                    .next
                    .push(json!({"operation":"browse","target":format!("@{name}")}));
            }
        }
        let mut steps = vec![];
        for bundle in &response.bundles {
            let alias = bundle["alias"].as_str().unwrap_or_default();
            let missing = response.diagnostics.iter().any(|d| {
                d.code == "INDEX_MISSING" && d.path.as_deref() == Some(&format!("@{alias}"))
            });
            if missing {
                response.next.push(json!({"operation":"sync","target":alias,"requires_authorization":true,"reason":"INDEX_MISSING"}));
                response
                    .next
                    .push(json!({"operation":"browse","target":format!("@{alias}"),"view":"live"}));
            }
            steps.push(json!({"bundle":alias,"operation":"lexical_retrieval","backend":bundle["lexical_index"]["backend"],"status":if missing {"index_missing"} else if bundle["lexical_index"].is_object() {"executed"} else {"unavailable"}}));
        }
        // Continuations must replay the public policy, not its conflicting legacy flags.
        for next in &mut response.next {
            if next["operation"] == "search" {
                let object = next.as_object_mut().expect("next action is an object");
                for key in ["lexical", "full_text", "content", "candidate_budget"] {
                    object.remove(key);
                }
                object.insert("strategy".into(), json!("auto"));
                object.insert("filters".into(), applied_filters(filter));
                if options.max_scan != usize::MAX && !object.contains_key("max_scan") {
                    object.insert("max_scan".into(), json!(options.max_scan));
                }
            }
        }
        let evidence_limited = codes.iter().any(|code| {
            matches!(
                code.as_str(),
                "EVIDENCE_INCOMPLETE" | "SECTION_LIMIT" | "EXCERPT_LIMIT" | "BUDGET_TOO_SMALL"
            )
        });
        response.data["topic"] = json!({
            "version":VERSION,"strategy":"auto","steps":steps,
            "ranking":"bm25-v1-exact-name-x2","metadata_weight":3,"body_weight":1,
            "evidence_strategy":"windows-sources-v1","relations":false,
            "filters":applied_filters(filter),"filter_basis":"caller_supplied_unverified"
        });
        response.data["recovery"] = json!({
            "conditions":conditions,"coverage_complete":complete,
            "has_more_results":response.page["has_more"],
            "evidence_limited":evidence_limited,"answer_sufficiency":"caller_judgment",
            "empty_scope":complete && empty
        });
        Ok(response)
    }
}

fn applied_filters(filter: &SearchFilter) -> Value {
    json!({"directory":filter.directory,"types":filter.types,"tags":filter.tags,
        "statuses":filter.statuses,"trusts":filter.trusts,"expiries":filter.expiries,"as_of":filter.as_of})
}
