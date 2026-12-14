//! Optional acceleration of the same scanned, filtered bm25-v1 corpus.
use crate::{RequestControl, SearchFilter, Snapshot};
use chrono::{DateTime, Utc};
use okf_core::lexical::{CorpusStatistics, Frequencies};
use std::collections::BTreeMap;

pub struct LexicalRequest<'a> {
    pub generation: &'a str,
    pub terms: &'a [String],
    pub filter: &'a SearchFilter,
    pub evaluated_at: DateTime<Utc>,
    pub scan_limit: usize,
    pub control: &'a RequestControl,
}

pub struct LexicalSelection {
    pub snapshot: Snapshot,
    pub frequencies: BTreeMap<String, Frequencies>,
    pub statistics: CorpusStatistics,
    /// Counts the unfiltered path prefix, not the number of matching documents.
    pub scanned: usize,
}
