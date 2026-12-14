use okf_adapters::SqliteIndex;
use okf_application::{
    index_generation, Index, IndexedDocument, LexicalRequest, RequestControl, SearchFilter,
    Snapshot,
};
use okf_core::{lexical::Bm25, Document};
use std::{
    sync::{atomic::AtomicBool, Arc},
    time::Duration,
};

fn control() -> RequestControl {
    RequestControl::new(Duration::from_secs(30), Arc::new(AtomicBool::new(false)))
}

#[test]
fn lexical_requests_check_cancellation_generation_and_term_bounds() {
    let home = tempfile::tempdir().unwrap();
    let index = SqliteIndex::open(&home.path().join("content.sqlite")).unwrap();
    let data = snapshot(&[("a.md", "---\ntype: Note\n---\nneedle")]);
    index.publish("book", None, &data).unwrap();
    let terms = vec!["needle".into()];
    let filter = SearchFilter::default();
    let control = control();
    let mut request = LexicalRequest {
        generation: "stale",
        terms: &terms,
        filter: &filter,
        evaluated_at: chrono::DateTime::UNIX_EPOCH,
        scan_limit: 100,
        control: &control,
    };
    assert_eq!(
        index.lexical("book", &request).err().unwrap().code,
        "INDEX_CHANGED"
    );
    request.generation = &data.generation;
    request.terms = &[];
    assert_eq!(
        index.lexical("book", &request).err().unwrap().code,
        "INVALID_ARGUMENT"
    );
    request.terms = &terms;
    let cancelled = RequestControl::new(Duration::from_secs(30), Arc::new(AtomicBool::new(true)));
    request.control = &cancelled;
    assert_eq!(
        index.lexical("book", &request).err().unwrap().code,
        "CANCELLED"
    );
}
fn snapshot(entries: &[(&str, &str)]) -> Snapshot {
    let documents: Vec<_> = entries
        .iter()
        .map(|(path, raw)| IndexedDocument {
            path: path.to_string(),
            raw: raw.to_string(),
            hash: okf_core::sha256(raw.as_bytes()),
        })
        .collect();
    Snapshot {
        generation: index_generation(
            None,
            documents.iter().map(|d| (d.path.as_str(), d.hash.as_str())),
        )
        .unwrap(),
        directories: Some(vec![]),
        upstream_revision: None,
        checked_at: "2030-01-01T00:00:00Z".into(),
        documents,
    }
}

#[test]
fn persisted_statistics_match_scan_with_nonmatches_filters_and_path_limits() {
    let home = tempfile::tempdir().unwrap();
    let path = home.path().join("content.sqlite");
    let index = SqliteIndex::open(&path).unwrap();
    let data = snapshot(&[
        (
            "a.md",
            "---\ntype: Note\ntags: [keep]\n---\nunrelated words",
        ),
        (
            "b.md",
            "---\ntype: Service\ntitle: refreshToken\n---\nrefresh_token 中国语言 İ i x",
        ),
        (
            "d/c.md",
            "---\ntype: Note\nstale_after: 2000-01-01T00:00:00Z\n---\n中国语言 refresh refresh",
        ),
        ("d/d.md", "---\ntype: Note\n---\nnone"),
        ("index.md", "# refresh"),
    ]);
    index.publish("book", None, &data).unwrap();
    drop(index);
    let index = SqliteIndex::open_read_only(&path).unwrap();
    let control = control();
    for query in [
        "refreshToken",
        "中国语言",
        "İ i x",
        "unknown",
        "refresh 中国",
    ] {
        for limit in [0, 1, 2, 3, 100] {
            for filter in [
                SearchFilter::default(),
                SearchFilter {
                    types: vec!["Note".into()],
                    ..Default::default()
                },
                SearchFilter {
                    directory: Some("d".into()),
                    ..Default::default()
                },
                SearchFilter {
                    expiries: vec!["expired".into()],
                    ..Default::default()
                },
            ] {
                let mut expected = Bm25::new(query);
                let terms = expected.terms.clone();
                let request = LexicalRequest {
                    generation: &data.generation,
                    terms: &terms,
                    filter: &filter,
                    evaluated_at: "2030-01-01T00:00:00Z".parse().unwrap(),
                    scan_limit: limit,
                    control: &control,
                };
                let selected = index.lexical("book", &request).unwrap().unwrap();
                let raw = index
                    .scoped_search("book", &data.generation, limit, filter.directory.as_deref())
                    .unwrap()
                    .unwrap();
                assert_eq!(selected.scanned, raw.documents.len());
                let mut observed = std::collections::BTreeMap::new();
                for entry in raw.documents {
                    let doc = Document::parse(&entry.raw).unwrap();
                    let card = doc.card(
                        entry.path.strip_suffix(".md").unwrap(),
                        request.evaluated_at,
                    );
                    if !filter.matches(&serde_json::to_value(&card).unwrap()) {
                        continue;
                    }
                    let f =
                        expected.observe(&card.search_fields_text(), &entry.raw[doc.body_start..]);
                    if !expected.matched_terms(&f).is_empty() {
                        observed.insert(entry.path, f);
                    }
                }
                assert_eq!(selected.frequencies, observed, "{query} {limit}");
                assert_eq!(selected.snapshot.documents.len(), observed.len());
                let mut actual = Bm25::new(query);
                actual.merge_statistics(&selected.statistics);
                for f in observed.values() {
                    assert_eq!(actual.score(f), expected.score(f));
                }
            }
        }
    }
    assert_eq!(
        index
            .verify("book", 100, &control)
            .unwrap()
            .unwrap()
            .failures,
        0
    );
}

#[test]
fn legacy_unknown_versions_and_mutations_fall_back_then_rebuild() {
    let home = tempfile::tempdir().unwrap();
    let path = home.path().join("content.sqlite");
    let index = SqliteIndex::open(&path).unwrap();
    let sql = rusqlite::Connection::open(&path).unwrap();
    let data = snapshot(&[("a.md", "---\ntype: Note\n---\nneedle")]);
    index.publish("book", None, &data).unwrap();
    let terms = vec!["needle".into()];
    let filter = SearchFilter::default();
    let control = control();
    let request = LexicalRequest {
        generation: &data.generation,
        terms: &terms,
        filter: &filter,
        evaluated_at: chrono::DateTime::UNIX_EPOCH,
        scan_limit: 100,
        control: &control,
    };
    for statement in [
        "DELETE FROM lexical_snapshots",
        "UPDATE lexical_snapshots SET version=99",
        "UPDATE lexical_snapshots SET tokenizer='future'",
        "DELETE FROM lexical_postings",
        "UPDATE lexical_documents SET metadata='{}'",
        "UPDATE documents SET raw=raw",
        "UPDATE snapshots SET checked_at=checked_at",
    ] {
        sql.execute(statement, []).unwrap();
        assert!(
            index.lexical("book", &request).unwrap().is_none(),
            "{statement}"
        );
        index
            .publish("book", Some(&data.generation), &data)
            .unwrap();
        assert_eq!(
            index
                .lexical("book", &request)
                .unwrap()
                .unwrap()
                .snapshot
                .documents
                .len(),
            1
        );
    }
    sql.execute_batch("DROP TABLE lexical_snapshots").unwrap();
    assert!(SqliteIndex::open_read_only(&path)
        .unwrap()
        .lexical("book", &request)
        .unwrap()
        .is_none());
}

#[test]
fn lexical_failure_rolls_back_all_indexes_and_clear_removes_derived_data() {
    let home = tempfile::tempdir().unwrap();
    let path = home.path().join("content.sqlite");
    let index = SqliteIndex::open(&path).unwrap();
    let sql = rusqlite::Connection::open(&path).unwrap();
    let data = snapshot(&[("a.md", "---\ntype: Note\n---\nneedle")]);
    index.publish("book", None, &data).unwrap();
    sql.execute_batch("CREATE TRIGGER fail_lexical BEFORE INSERT ON lexical_postings BEGIN SELECT RAISE(ABORT,'injected'); END;").unwrap();
    let changed = snapshot(&[("b.md", "---\ntype: Note\n---\nchanged")]);
    assert!(index
        .publish("book", Some(&data.generation), &changed)
        .is_err());
    assert_eq!(
        index.load("book").unwrap().unwrap().generation,
        data.generation
    );
    assert_eq!(
        index
            .verify("book", 100, &control())
            .unwrap()
            .unwrap()
            .failures,
        0
    );
    sql.execute_batch("DROP TRIGGER fail_lexical").unwrap();
    index.clear("book").unwrap();
    for table in ["lexical_snapshots", "lexical_documents", "lexical_postings"] {
        assert_eq!(
            sql.query_row(&format!("SELECT COUNT(*) FROM {table}"), [], |r| r
                .get::<_, usize>(0))
                .unwrap(),
            0
        );
    }
}

#[test]
fn overflow_is_an_explicit_whole_bundle_fallback() {
    let home = tempfile::tempdir().unwrap();
    let path = home.path().join("content.sqlite");
    let index = SqliteIndex::open(&path).unwrap();
    for body in [
        "x".repeat(1025),
        (0..4100).map(|n| format!("term{n} ")).collect::<String>(),
    ] {
        let data = snapshot(&[("a.md", &format!("---\ntype: Note\n---\n{body}"))]);
        let expected = index.stats("book").unwrap().map(|s| s.generation);
        index.publish("book", expected.as_deref(), &data).unwrap();
        let sql = rusqlite::Connection::open(&path).unwrap();
        assert_eq!(
            sql.query_row("SELECT state FROM lexical_snapshots", [], |r| r
                .get::<_, String>(0))
                .unwrap(),
            "overflow"
        );
        assert_eq!(
            sql.query_row("SELECT COUNT(*) FROM lexical_documents", [], |r| r
                .get::<_, usize>(0))
                .unwrap(),
            0
        );
        assert_eq!(
            index
                .verify("book", 100, &control())
                .unwrap()
                .unwrap()
                .failures,
            0
        );
    }
}

#[test]
fn verify_recomputes_vectors_and_queries_reject_bad_metadata() {
    let home = tempfile::tempdir().unwrap();
    let path = home.path().join("content.sqlite");
    let index = SqliteIndex::open(&path).unwrap();
    let sql = rusqlite::Connection::open(&path).unwrap();
    let data = snapshot(&[("a.md", "---\ntype: Note\n---\nneedle")]);
    index.publish("book", None, &data).unwrap();
    sql.execute_batch("UPDATE lexical_postings SET body_tf=0 WHERE term='needle'; UPDATE lexical_snapshots SET state='ready';").unwrap();
    assert!(index
        .verify("book", 100, &control())
        .unwrap()
        .unwrap()
        .findings
        .iter()
        .any(|(_, e)| e.code == "INDEX_LEXICAL_CORRUPT"));
    index
        .publish("book", Some(&data.generation), &data)
        .unwrap();
    sql.execute_batch(
        "UPDATE lexical_documents SET metadata='{}'; UPDATE lexical_snapshots SET state='ready';",
    )
    .unwrap();
    let terms = vec!["needle".into()];
    let filter = SearchFilter::default();
    let control = control();
    let request = LexicalRequest {
        generation: &data.generation,
        terms: &terms,
        filter: &filter,
        evaluated_at: chrono::DateTime::UNIX_EPOCH,
        scan_limit: 100,
        control: &control,
    };
    assert_eq!(
        index.lexical("book", &request).err().unwrap().code,
        "INDEX_LEXICAL_CORRUPT"
    );
}
