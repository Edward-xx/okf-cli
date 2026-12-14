//! Bounded-corpus BM25 ranking. Scores describe the scanned corpus, not confidence.
use std::collections::{BTreeMap, BTreeSet};

fn cjk(c: char) -> bool {
    matches!(c as u32, 0x3400..=0x9fff | 0x20000..=0x323af | 0x3040..=0x30ff | 0xac00..=0xd7af)
}

/// Split identifiers and words; contiguous CJK runs use overlapping bigrams.
/// Singleton CJK runs stay searchable. No translation or synonym inference.
pub fn tokens(text: &str) -> Vec<String> {
    let mut result = Vec::new();
    visit_tokens(text, |token, _| {
        result.push(token.to_owned());
        true
    });
    result
}

/// Visit normalized tokens with their original UTF-8 byte ranges.
/// Returning false stops enumeration; false is also returned to the caller.
pub fn visit_tokens(
    text: &str,
    mut visit: impl FnMut(&str, std::ops::Range<usize>) -> bool,
) -> bool {
    let mut word = String::new();
    let mut word_start = 0;
    let mut asian = Vec::new();
    let flush_word =
        |word: &mut String,
         start,
         end,
         visit: &mut dyn FnMut(&str, std::ops::Range<usize>) -> bool| {
            if !word.is_empty() && !visit(&std::mem::take(word).to_lowercase(), start..end) {
                return false;
            }
            true
        };
    let flush_asian =
        |run: &mut Vec<(usize, char)>,
         visit: &mut dyn FnMut(&str, std::ops::Range<usize>) -> bool| {
            if run.len() == 1 {
                let (start, ch) = run[0];
                if !visit(&ch.to_string(), start..start + ch.len_utf8()) {
                    return false;
                }
            } else {
                for pair in run.windows(2) {
                    let token: String = pair.iter().map(|(_, ch)| ch).collect();
                    if !visit(&token, pair[0].0..pair[1].0 + pair[1].1.len_utf8()) {
                        return false;
                    }
                }
            }
            run.clear();
            true
        };
    let mut previous_lower = false;
    for (offset, ch) in text.char_indices() {
        if cjk(ch) {
            if !flush_word(&mut word, word_start, offset, &mut visit) {
                return false;
            }
            asian.push((offset, ch));
        } else {
            if !flush_asian(&mut asian, &mut visit) {
                return false;
            }
            // Keep combining marks attached to their word. In particular,
            // U+0130 lowercases to i + U+0307; query and source must agree.
            let combining = matches!(ch as u32, 0x0300..=0x036f | 0x1ab0..=0x1aff | 0x1dc0..=0x1dff | 0x20d0..=0x20ff | 0xfe20..=0xfe2f);
            if ch.is_alphanumeric() || (combining && !word.is_empty()) {
                if ch.is_uppercase()
                    && previous_lower
                    && !flush_word(&mut word, word_start, offset, &mut visit)
                {
                    return false;
                }
                if word.is_empty() {
                    word_start = offset;
                }
                word.push(ch);
            } else if !flush_word(&mut word, word_start, offset, &mut visit) {
                return false;
            }
        }
        previous_lower = ch.is_lowercase();
    }
    flush_word(&mut word, word_start, text.len(), &mut visit) && flush_asian(&mut asian, &mut visit)
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Frequencies {
    pub length: usize,
    pub counts: Vec<usize>,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct CorpusStatistics {
    pub documents: usize,
    pub total_length: usize,
    pub document_frequency: Vec<usize>,
}

/// Versioned, query-independent data. Field counts remain separate so weights
/// are applied by the same bm25-v1 formula at query time.
pub const TOKENIZER_VERSION: &str = "tokens-v1";
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct TermVector {
    pub metadata_length: usize,
    pub body_length: usize,
    pub terms: BTreeMap<String, (usize, usize)>,
}

pub fn term_vector(metadata: &str, body: &str) -> Option<TermVector> {
    let mut result = TermVector {
        metadata_length: 0,
        body_length: 0,
        terms: BTreeMap::new(),
    };
    for (text, metadata) in [(metadata, true), (body, false)] {
        if !visit_tokens(text, |term, _| {
            if term.len() > 1024 || (!result.terms.contains_key(term) && result.terms.len() == 4096)
            {
                return false;
            }
            let counts = result.terms.entry(term.to_owned()).or_default();
            if metadata {
                counts.0 += 1;
                result.metadata_length += 1;
            } else {
                counts.1 += 1;
                result.body_length += 1;
            }
            true
        }) {
            return None;
        }
    }
    Some(result)
}

pub struct Bm25 {
    pub terms: Vec<String>,
    documents: usize,
    total_length: usize,
    document_frequency: Vec<usize>,
}

impl Bm25 {
    pub fn merge_statistics(&mut self, statistics: &CorpusStatistics) {
        self.documents += statistics.documents;
        self.total_length += statistics.total_length;
        for (frequency, count) in self
            .document_frequency
            .iter_mut()
            .zip(&statistics.document_frequency)
        {
            *frequency += count;
        }
    }
    pub fn new(query: &str) -> Self {
        let terms: Vec<_> = tokens(query)
            .into_iter()
            .collect::<BTreeSet<_>>()
            .into_iter()
            .collect();
        Self {
            document_frequency: vec![0; terms.len()],
            terms,
            documents: 0,
            total_length: 0,
        }
    }

    /// Metadata has weight three; bodies retain their original text and offsets.
    pub fn observe(&mut self, metadata: &str, body: &str) -> Frequencies {
        let mut length = 0;
        let mut counts = vec![0; self.terms.len()];
        let lookup: BTreeMap<_, _> = self
            .terms
            .iter()
            .enumerate()
            .map(|(i, t)| (t.as_str(), i))
            .collect();
        for (text, weight) in [(metadata, 3), (body, 1)] {
            for token in tokens(text) {
                length += weight;
                if let Some(&index) = lookup.get(token.as_str()) {
                    counts[index] += weight;
                }
            }
        }
        self.documents += 1;
        self.total_length += length;
        for (frequency, count) in self.document_frequency.iter_mut().zip(&counts) {
            *frequency += usize::from(*count > 0);
        }
        Frequencies { length, counts }
    }

    pub fn matched_terms(&self, document: &Frequencies) -> Vec<String> {
        self.terms
            .iter()
            .zip(&document.counts)
            .filter(|(_, count)| **count > 0)
            .map(|(term, _)| term.clone())
            .collect()
    }

    pub fn score(&self, document: &Frequencies) -> f64 {
        let average = self.total_length as f64 / self.documents.max(1) as f64;
        document
            .counts
            .iter()
            .zip(&self.document_frequency)
            .map(|(&count, &frequency)| {
                if count == 0 {
                    return 0.0;
                }
                let idf = (1.0
                    + (self.documents as f64 - frequency as f64 + 0.5) / (frequency as f64 + 0.5))
                    .ln();
                let normalization = 1.2 * (0.25 + 0.75 * document.length as f64 / average.max(1.0));
                idf * (count as f64 * 2.2) / (count as f64 + normalization)
            })
            .sum()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn token_ranges_preserve_original_unicode_and_identifier_bytes() {
        let raw = "İ refreshToken 认证失败 中";
        let mut observed = vec![];
        assert!(visit_tokens(raw, |token, range| {
            observed.push((token.to_owned(), raw[range].to_owned()));
            true
        }));
        assert_eq!(
            observed,
            vec![
                ("i\u{307}".into(), "İ".into()),
                ("refresh".into(), "refresh".into()),
                ("token".into(), "Token".into()),
                ("认证".into(), "认证".into()),
                ("证失".into(), "证失".into()),
                ("失败".into(), "失败".into()),
                ("中".into(), "中".into()),
            ]
        );
        let mut count = 0;
        assert!(!visit_tokens(raw, |_, _| {
            count += 1;
            count < 3
        }));
        assert_eq!(count, 3);
    }

    #[test]
    fn tokenizes_cjk_and_identifiers_without_crossing_boundaries() {
        assert_eq!(
            tokens("如何刷新令牌？okf_semanticSearch AUTH-4032"),
            [
                "如何", "何刷", "刷新", "新令", "令牌", "okf", "semantic", "search", "auth", "4032"
            ]
        );
        assert_eq!(tokens("猫 a 猫咪"), ["猫", "a", "猫咪"]);
        assert_eq!(
            tokens("İstanbul i\u{0307}stanbul"),
            ["i\u{0307}stanbul", "i\u{0307}stanbul"]
        );
    }

    #[test]
    fn ranks_rare_terms_and_preserves_partial_matches() {
        let mut ranker = Bm25::new("how refresh token expired");
        let relevant = ranker.observe("Token refresh", "Refresh expired credentials.");
        let generic = ranker.observe("Token", &"token storage ".repeat(100));
        let unrelated = ranker.observe("Billing", "Payment processing.");
        assert!(ranker.score(&relevant) > ranker.score(&generic));
        assert!(ranker.score(&generic) > 0.0);
        assert_eq!(ranker.score(&unrelated), 0.0);
        assert!(!ranker.matched_terms(&relevant).contains(&"how".into()));
        assert!(ranker.score(&relevant).is_finite());
    }
}
