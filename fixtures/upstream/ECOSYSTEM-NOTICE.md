# Additional ecosystem samples

Original sample files and reference sources are redistributed without byte edits.
Local path relocation is recorded by each manifest entry's `source_path` and
`path`. Copyright and attribution remain with the upstream contributors.

| Local source | Upstream / immutable commit | License copies |
| --- | --- | --- |
| `compiler` | GoogleCloudPlatform/knowledge-compiler, v1.3.0, `434e5a23054319286d79ead45ee32e511c7749ba` | `compiler/LICENSE` (Apache-2.0) |
| `kcmd` | GoogleCloudPlatform/knowledge-catalog, `584bf47192d3e38a312a15d8627f107c86ebf570` | `kcmd/LICENSE.md`, `kcmd/toolbox/mdcode/LICENSE` (Apache-2.0) |

The pinned trees contain no NOTICE file. `manifest.json` records individual file
SHA-256 and Git blob SHA-1 identities. Standard offline integrity checks verify
these sources; `track: false` freezes them instead of following repository HEAD.
The pinned product documentation is a format reference, not the OKF normative
specification and not an instruction to install or run producer tools.

The compiler bundle includes its full starter vault Markdown, including raw
briefs and indexes. The kcmd bundle is the upstream `demo/okf/catalog` example;
it is not claimed to be a live pull result. Project-authored boundary samples are
kept separately under `fixtures/ecosystem/`.
