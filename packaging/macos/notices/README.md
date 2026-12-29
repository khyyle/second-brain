# macOS third-party notices

## When dependencies change

- **Python:** Check the new wheel for complete license texts before updating the version keys in [SUPPLEMENTS](../python_notices.py). If a text is still missing, verify it against the matching upstream release below.
- **Node:** Recheck the source URLs in [NODE-SUPPLEMENT.txt](NODE-SUPPLEMENT.txt) when the target platform or [production lock](../../../src/second_brain/cloud_llm/pi/package-lock.json) changes. The reviewed lock SHA-256 is `c1c94e08ed533c22a43cef2ca3a890e89fd9723f48ab9bb3bef5e8ccd59a9916`.
- **OpenCV:** Inspect the linked FFmpeg libraries in the built app. Wheels with the same Python license label have shipped different codec licenses.

## Supplement sources

| Text | Upstream |
| --- | --- |
| ANTLR | [ANTLR 4.9.3](https://github.com/antlr/antlr4/blob/4.9.3/LICENSE.txt) |
| Apache-2.0 | [Tokenizers 0.22.2](https://github.com/huggingface/tokenizers/blob/v0.22.2/LICENSE) and [SentencePiece 0.2.1](https://github.com/google/sentencepiece/blob/v0.2.1/LICENSE) |
| PyObjC | [Core](https://github.com/ronaldoussoren/pyobjc/blob/v12.1/pyobjc-core/License.txt), [CoreML](https://github.com/ronaldoussoren/pyobjc/blob/v12.1/pyobjc-framework-CoreML/License.txt) and [Vision](https://github.com/ronaldoussoren/pyobjc/blob/v12.1/pyobjc-framework-Vision/License.txt), 12.1 |
| RapidOCR | [RapidOCR 3.8.0](https://github.com/RapidAI/RapidOCR/blob/v3.8.0/LICENSE), including its copyright line |
| sqlite-vec | [MIT option, 0.1.9](https://github.com/asg017/sqlite-vec/blob/v0.1.9/LICENSE-MIT) |
| Adobe Core 14 | [Companion readme for the 14 standard AFMs](https://github.com/matplotlib/matplotlib/blob/v3.10.8/lib/matplotlib/mpl-data/fonts/pdfcorefonts/readme.txt). Preserve verbatim, including whitespace. |
| AMSFonts | [OFL and reserved names](https://mirrors.ctan.org/fonts/amsfonts/doc/OFL.txt) for the 143 TeX AFMs |
| Adobe glyphs and PDFBox | Headers of [glyphlist.dat and zapfdingbats.dat](https://github.com/docling-project/docling-parse/tree/v5.8.0/docling_parse/pdf_resources/glyphs/standard); [PDFBox NOTICE](https://github.com/apache/pdfbox/blob/2.0.18/NOTICE.txt) for additional.dat. The CMap license ships separately with the CMaps. |

## Before releasing a new build

Run `make package-check` on Apple Silicon and inspect `Second Brain.app/Contents/Resources/licenses/`. Verify permission for the bundled assets separately. A passing check cannot establish redistribution rights.

Provide required notices and corresponding source alongside the binary. For example, GitHub’s automatic source archive of Second Brain omits the bundled Git executable’s source, patches, build and installation scripts. Check the actual download assets before publishing.
