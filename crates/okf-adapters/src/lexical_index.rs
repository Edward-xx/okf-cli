use super::*;
use okf_application::{LexicalRequest, LexicalSelection};
use okf_core::{
    lexical::{term_vector, CorpusStatistics, Frequencies, TOKENIZER_VERSION},
    Document,
};
use std::collections::BTreeMap;

const MAX_POSTINGS: usize = 1_000_000;

pub(super) fn schema(connection: &Connection) -> Result<()> {
    connection.execute_batch("CREATE TABLE IF NOT EXISTS lexical_snapshots(bundle TEXT PRIMARY KEY,generation TEXT NOT NULL,version INTEGER NOT NULL,tokenizer TEXT NOT NULL,state TEXT NOT NULL,documents INTEGER NOT NULL,postings INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS lexical_documents(bundle TEXT NOT NULL,path TEXT NOT NULL,hash TEXT NOT NULL,metadata TEXT NOT NULL,metadata_hash TEXT NOT NULL,metadata_length INTEGER NOT NULL,body_length INTEGER NOT NULL,PRIMARY KEY(bundle,path));
        CREATE TABLE IF NOT EXISTS lexical_postings(bundle TEXT NOT NULL,term TEXT NOT NULL,path TEXT NOT NULL,metadata_tf INTEGER NOT NULL,body_tf INTEGER NOT NULL,PRIMARY KEY(bundle,term,path)) WITHOUT ROWID;
        CREATE INDEX IF NOT EXISTS lexical_paths ON lexical_postings(bundle,path,term);").map_err(Error::io)?;
    for table in [
        "documents",
        "snapshots",
        "lexical_documents",
        "lexical_postings",
    ] {
        for (event, references) in [
            ("insert", vec!["new"]),
            ("delete", vec!["old"]),
            ("update", vec!["old", "new"]),
        ] {
            let statements = references
                .iter()
                .map(|r| {
                    format!("UPDATE lexical_snapshots SET state='invalid' WHERE bundle={r}.bundle;")
                })
                .collect::<String>();
            connection.execute_batch(&format!("CREATE TRIGGER IF NOT EXISTS lexical_{table}_{event} AFTER {event} ON {table} BEGIN {statements} END;")).map_err(Error::io)?;
        }
    }
    Ok(())
}

pub(super) fn clear(tx: &Transaction<'_>, key: &str) -> Result<()> {
    for table in ["lexical_snapshots", "lexical_documents", "lexical_postings"] {
        tx.execute(&format!("DELETE FROM {table} WHERE bundle=?1"), [key])
            .map_err(Error::io)?;
    }
    Ok(())
}

fn data(path: &str, raw: &str) -> Result<(String, Option<okf_core::lexical::TermVector>)> {
    let doc = Document::parse(raw)?;
    let metadata = serde_json::to_string(&doc.frontmatter).map_err(Error::io)?;
    let card = doc.card(
        path.strip_suffix(".md").unwrap_or(path),
        chrono::DateTime::UNIX_EPOCH,
    );
    Ok((
        metadata,
        term_vector(&card.search_fields_text(), &raw[doc.body_start..]),
    ))
}

pub(super) fn publish(
    tx: &Transaction<'_>,
    key: &str,
    snapshot: &Snapshot,
    control: &RequestControl,
) -> Result<()> {
    clear(tx, key)?;
    let (mut documents, mut postings) = (0usize, 0usize);
    let mut state = "ready";
    let mut insert = tx
        .prepare("INSERT INTO lexical_postings VALUES(?1,?2,?3,?4,?5)")
        .map_err(Error::io)?;
    for doc in &snapshot.documents {
        control.check()?;
        if okf_core::classify(&doc.path, &doc.raw)?.is_none() {
            continue;
        }
        let (metadata, vector) = data(&doc.path, &doc.raw)?;
        let Some(vector) = vector.filter(|v| v.terms.len() <= MAX_POSTINGS - postings) else {
            clear(tx, key)?;
            documents = 0;
            postings = 0;
            state = "overflow";
            break;
        };
        tx.execute(
            "INSERT INTO lexical_documents VALUES(?1,?2,?3,?4,?5,?6,?7)",
            params![
                key,
                doc.path,
                doc.hash,
                metadata,
                okf_core::sha256(metadata.as_bytes()),
                vector.metadata_length,
                vector.body_length
            ],
        )
        .map_err(Error::io)?;
        for (term, (metadata_tf, body_tf)) in vector.terms {
            if postings % 256 == 0 {
                control.check()?;
            }
            insert
                .execute(params![key, term, doc.path, metadata_tf, body_tf])
                .map_err(Error::io)?;
            postings += 1;
        }
        documents += 1;
    }
    tx.execute(
        "INSERT INTO lexical_snapshots VALUES(?1,?2,1,?3,?4,?5,?6)",
        params![
            key,
            snapshot.generation,
            TOKENIZER_VERSION,
            state,
            documents,
            postings
        ],
    )
    .map_err(Error::io)?;
    Ok(())
}

fn corrupt() -> Error {
    Error::new(
        "INDEX_LEXICAL_CORRUPT",
        "lexical index is inconsistent; run sync to rebuild",
        5,
    )
}

pub(super) fn valid(
    tx: &Transaction<'_>,
    key: &str,
    generation: &str,
    verify: bool,
) -> Result<bool> {
    let exists: bool = tx.query_row("SELECT EXISTS(SELECT 1 FROM sqlite_master WHERE name='lexical_snapshots' AND type='table')", [], |r| r.get(0)).map_err(Error::io)?;
    if !exists {
        return Ok(false);
    }
    let row: Option<(String,i64,String,String,usize,usize)> = tx.query_row("SELECT generation,version,tokenizer,state,documents,postings FROM lexical_snapshots WHERE bundle=?1", [key], |r| Ok((r.get(0)?,r.get(1)?,r.get(2)?,r.get(3)?,r.get(4)?,r.get(5)?))).optional().map_err(Error::io)?;
    let Some((stored, version, tokenizer, state, documents, postings)) = row else {
        return Ok(false);
    };
    if version != 1 || tokenizer != TOKENIZER_VERSION || state == "overflow" {
        return Ok(false);
    }
    if state != "ready" || stored != generation {
        return if verify { Err(corrupt()) } else { Ok(false) };
    }
    if documents > MAX_INDEX_DOCUMENTS || postings > MAX_POSTINGS {
        return Err(corrupt());
    }
    if verify {
        let actual: (usize,usize,usize) = tx.query_row(&format!("SELECT (SELECT COUNT(*) FROM lexical_documents WHERE bundle=?1),(SELECT COUNT(*) FROM lexical_postings WHERE bundle=?1),(SELECT COUNT(*) FROM documents WHERE bundle=?1 AND {CONCEPT})"), [key], |r| Ok((r.get(0)?,r.get(1)?,r.get(2)?))).map_err(Error::io)?;
        if actual != (documents, postings, documents) {
            return Err(corrupt());
        }
    }
    Ok(true)
}

pub(super) fn verify_document(
    tx: &Transaction<'_>,
    key: &str,
    path: &str,
    raw: &str,
    hash: &str,
) -> Result<()> {
    if okf_core::classify(path, raw)?.is_none() {
        return Ok(());
    }
    let (expected, vector) = data(path, raw)?;
    let vector = vector.ok_or_else(corrupt)?;
    let row: Option<(String,String,String,usize,usize)> = tx.query_row("SELECT hash,metadata,metadata_hash,metadata_length,body_length FROM lexical_documents WHERE bundle=?1 AND path=?2", params![key,path], |r| Ok((r.get(0)?,r.get(1)?,r.get(2)?,r.get(3)?,r.get(4)?))).optional().map_err(Error::io)?;
    if row
        != Some((
            hash.to_owned(),
            expected.clone(),
            okf_core::sha256(expected.as_bytes()),
            vector.metadata_length,
            vector.body_length,
        ))
    {
        return Err(corrupt());
    }
    let mut stmt = tx.prepare("SELECT term,metadata_tf,body_tf FROM lexical_postings WHERE bundle=?1 AND path=?2 ORDER BY term LIMIT 4097").map_err(Error::io)?;
    let terms = stmt
        .query_map(params![key, path], |r| {
            Ok((
                r.get::<_, String>(0)?,
                (r.get::<_, usize>(1)?, r.get::<_, usize>(2)?),
            ))
        })
        .map_err(Error::io)?
        .collect::<std::result::Result<BTreeMap<_, _>, _>>()
        .map_err(Error::io)?;
    if terms != vector.terms {
        return Err(corrupt());
    }
    Ok(())
}

pub(super) fn select(
    index: &SqliteIndex,
    key: &str,
    request: &LexicalRequest<'_>,
) -> Result<Option<LexicalSelection>> {
    request.control.check()?;
    if request.terms.is_empty() || request.terms.len() > 64 {
        return Err(Error::new(
            "INVALID_ARGUMENT",
            "lexical request requires 1 to 64 terms",
            2,
        ));
    }
    let tx = index.0.unchecked_transaction().map_err(Error::io)?;
    let Some(header) = header(&tx, key)? else {
        return Ok(None);
    };
    if header.generation != request.generation {
        return Err(Error::new(
            "INDEX_CHANGED",
            "index refreshed during query; repeat search",
            6,
        ));
    }
    if !valid(&tx, key, request.generation, false)? {
        return Ok(None);
    }
    let (lower, upper) = directory_bounds(request.filter.directory.as_deref())?;
    let mut statistics = CorpusStatistics {
        documents: 0,
        total_length: 0,
        document_frequency: vec![0; request.terms.len()],
    };
    let mut accepted = BTreeMap::new();
    let mut scanned = 0;
    let mut last = String::new();
    // Limit the original path prefix before filtering or matching terms.
    let mut stmt = tx.prepare(&format!("SELECT d.path,d.hash,l.hash,l.metadata,l.metadata_hash,l.metadata_length,l.body_length FROM (SELECT path,hash FROM documents WHERE bundle=?1 AND {CONCEPT} AND path>=?2 AND (?3 IS NULL OR path<?3) ORDER BY path LIMIT ?4) d LEFT JOIN lexical_documents l ON l.bundle=?1 AND l.path=d.path ORDER BY d.path")).map_err(Error::io)?;
    let mut rows = stmt
        .query(params![
            key,
            lower,
            upper,
            request.scan_limit.min(MAX_INDEX_DOCUMENTS)
        ])
        .map_err(Error::io)?;
    while let Some(row) = rows.next().map_err(Error::io)? {
        request.control.check()?;
        let path: String = row.get(0).map_err(Error::io)?;
        let hash: String = row.get(1).map_err(Error::io)?;
        let stored: Option<String> = row.get(2).map_err(Error::io)?;
        if stored.as_ref() != Some(&hash) {
            return Err(corrupt());
        }
        let metadata: String = row.get(3).map_err(Error::io)?;
        let checksum: String = row.get(4).map_err(Error::io)?;
        let ml: usize = row.get(5).map_err(Error::io)?;
        let bl: usize = row.get(6).map_err(Error::io)?;
        if checksum != okf_core::sha256(metadata.as_bytes())
            || ml > MAX_INDEX_BYTES
            || bl > MAX_INDEX_BYTES
        {
            return Err(corrupt());
        }
        scanned += 1;
        last.clone_from(&path);
        let doc = Document {
            frontmatter: serde_json::from_str(&metadata).map_err(|_| corrupt())?,
            body_start: 0,
        };
        let card = doc.card(
            path.strip_suffix(".md").unwrap_or(&path),
            request.evaluated_at,
        );
        if request
            .filter
            .matches(&serde_json::to_value(card).map_err(Error::io)?)
        {
            statistics.documents += 1;
            statistics.total_length += ml * 3 + bl;
            accepted.insert(path, (ml, bl, hash));
        }
    }
    let mut frequencies = BTreeMap::<String, Frequencies>::new();
    let mut stmt = tx.prepare("SELECT path,metadata_tf,body_tf FROM lexical_postings WHERE bundle=?1 AND term=?2 AND path>=?3 AND path<=?4 ORDER BY path").map_err(Error::io)?;
    if scanned > 0 {
        for (i, term) in request.terms.iter().enumerate() {
            let mut rows = stmt
                .query(params![key, term, lower, last])
                .map_err(Error::io)?;
            while let Some(row) = rows.next().map_err(Error::io)? {
                request.control.check()?;
                let path: String = row.get(0).map_err(Error::io)?;
                let Some((ml, bl, _)) = accepted.get(&path) else {
                    continue;
                };
                let mt: usize = row.get(1).map_err(Error::io)?;
                let bt: usize = row.get(2).map_err(Error::io)?;
                if mt > *ml || bt > *bl || mt + bt == 0 {
                    return Err(corrupt());
                }
                let f = frequencies.entry(path).or_insert_with(|| Frequencies {
                    length: ml * 3 + bl,
                    counts: vec![0; request.terms.len()],
                });
                f.counts[i] = mt * 3 + bt;
                statistics.document_frequency[i] += 1;
            }
        }
    }
    let mut documents = Vec::new();
    let mut stmt = tx
        .prepare("SELECT raw,hash,generation FROM documents WHERE bundle=?1 AND path=?2")
        .map_err(Error::io)?;
    for path in frequencies.keys() {
        request.control.check()?;
        let (raw, hash, generation): (String, String, String) = stmt
            .query_row(params![key, path], |r| {
                Ok((r.get(0)?, r.get(1)?, r.get(2)?))
            })
            .map_err(Error::io)?;
        if generation != header.generation
            || hash != accepted[path].2
            || okf_core::sha256(raw.as_bytes()) != hash
        {
            return Err(corrupt());
        }
        okf_core::logical_path(path)?;
        documents.push(IndexedDocument {
            path: path.clone(),
            hash,
            raw,
        });
    }
    Ok(Some(LexicalSelection {
        snapshot: Snapshot {
            generation: header.generation,
            upstream_revision: header.upstream_revision,
            checked_at: header.checked_at,
            directories: None,
            documents,
        },
        frequencies,
        statistics,
        scanned,
    }))
}
