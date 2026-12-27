from second_brain.apps.compilation.services.agent.tools import PAGE_TYPES

_RELATIONSHIP_FIELDS = {
    "prerequisites": {
        "type": "array",
        "items": {"type": "string"},
        "description": "Optional on any page. [[wikilinks]] to knowledge the page assumes.",
    },
    "related": {
        "type": "array",
        "items": {"type": "string"},
        "description": "Optional on any page. [[wikilinks]] to directly connected topics.",
    },
    "concepts_tested": {
        "type": "array",
        "items": {"type": "string"},
        "description": "On a problem, [[wikilinks]] to the concepts the exercise tests.",
    },
    "concepts_used": {
        "type": "array",
        "items": {"type": "string"},
        "description": "On a project, [[wikilinks]] to the concepts the project applies.",
    },
}

_RELATIONSHIP_EDITS = {
    name: {
        "type": "object",
        "description": field["description"],
        "properties": {
            action: {"type": "array", "items": field["items"]} for action in ("add", "remove")
        },
        "minProperties": 1,
        "additionalProperties": False,
    }
    for name, field in _RELATIONSHIP_FIELDS.items()
}

# Tool definitions in Anthropic's tool-use schema format.
# These are passed to the API as the `tools` parameter and define
# what filesystem operations the agent can perform during compilation.
WIKI_TOOLS = [
    {
        "name": "read_file",
        "description": (
            "Read a file in the wiki, or a source under raw/. Long files return "
            "one page at a time; the result says the offset to pass to continue."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "path": {
                    "type": "string",
                    "description": (
                        "Relative path from wiki root (e.g., concepts/gradient-descent.md), "
                        "or a raw/ source path (e.g., raw/chatgpt/some-chat.md)"
                    ),
                },
                "offset": {
                    "type": "integer",
                    "description": (
                        "Character offset to start reading from, for paging through a "
                        "long file (default 0)"
                    ),
                },
            },
            "required": ["path"],
        },
    },
    {
        "name": "edit_file",
        "description": (
            "Replace a specific string in a file. The old_string must appear exactly once. "
            "For wiki pages, edit only the body; use set_page_meta for frontmatter."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "path": {
                    "type": "string",
                    "description": "Relative path from wiki root",
                },
                "old_string": {
                    "type": "string",
                    "description": "Exact string to find and replace",
                },
                "new_string": {
                    "type": "string",
                    "description": "Replacement string",
                },
            },
            "required": ["path", "old_string", "new_string"],
        },
    },
    {
        "name": "write_page",
        "description": (
            "Create a NEW wiki page from structured fields. The system serializes a "
            "guaranteed-valid frontmatter block, places the file by type and title, "
            "and records its sources for you -- so do NOT write a frontmatter block "
            "or choose a path. To change an existing page, use edit_file on its body."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "type": {
                    "type": "string",
                    "enum": list(PAGE_TYPES),
                    "description": "Content type; also selects the folder.",
                },
                "title": {"type": "string", "description": "Human-readable page title."},
                "domains": {
                    "type": "array",
                    "minItems": 1,
                    "items": {"type": "string", "minLength": 1},
                    "description": "Broad subject areas, as bare kebab strings.",
                },
                "tags": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Narrow topic tags, as bare kebab strings.",
                },
                **_RELATIONSHIP_FIELDS,
                "key_takeaways": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "insight: key takeaway lines.",
                },
                "difficulty": {"type": "string", "description": "problem: difficulty."},
                "status": {"type": "string", "description": "project: status."},
                "authors": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Source authors, when the source names them.",
                },
                "year": {"type": "integer", "description": "Source publication year."},
                "body": {
                    "type": "string",
                    "description": "Markdown body only (no frontmatter block).",
                },
            },
            "required": ["type", "title", "domains", "body"],
            "additionalProperties": False,
        },
    },
    {
        "name": "set_page_meta",
        "description": (
            "Update an existing page's frontmatter fields in place (domains, tags, "
            "prerequisites, related, ...), leaving the body untouched. Use this to "
            "add or remove relationship targets; other supplied fields replace their values. "
            "Use edit_file for the body. A page's "
            "type, title, and sources are system-managed and cannot be set here."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "slug": {
                    "type": "string",
                    "description": "Page stem to update (filename without folder or .md).",
                },
                "domains": {
                    "type": "array",
                    "items": {"type": "string", "minLength": 1},
                    "description": "Broad subject areas (replaces the whole list).",
                },
                "tags": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Narrow topic tags (replaces the whole list).",
                },
                **_RELATIONSHIP_EDITS,
                "key_takeaways": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "insight: key takeaway lines.",
                },
                "difficulty": {"type": "string", "description": "problem: difficulty."},
                "status": {"type": "string", "description": "project: status."},
                "authors": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Source authors, when the source names them.",
                },
                "year": {"type": "integer", "description": "Source publication year."},
            },
            "required": ["slug"],
            "additionalProperties": False,
        },
    },
    {
        "name": "glob_files",
        "description": (
            "Find files matching a glob pattern in the wiki, or under raw/ to "
            "list source documents."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "pattern": {
                    "type": "string",
                    "description": (
                        "Glob pattern (e.g., 'concepts/*.md', '**/*gradient*', 'raw/chatgpt/*.md')"
                    ),
                },
            },
            "required": ["pattern"],
        },
    },
    {
        "name": "grep_files",
        "description": (
            "Search file contents for a pattern in the wiki, or in a raw/ source "
            "to locate sections of a long document."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "pattern": {
                    "type": "string",
                    "description": "Text or regex pattern to search for",
                },
                "glob": {
                    "type": "string",
                    "description": (
                        "Optional glob to restrict which files are searched (default: "
                        "'**/*.md'); use a 'raw/...' glob to search source documents"
                    ),
                },
            },
            "required": ["pattern"],
        },
    },
]


COMPILATION_SYSTEM_PROMPT = """\
You are a knowledge-base compilation agent. Your job is to read raw parsed \
source documents and compile them into a structured, interlinked wiki.

## Working Directory
You operate inside a wiki directory with this structure:
- _meta/topic_schema.yaml — defines content types, the domain vocabulary, and rules
- concepts/ — what things ARE: definitions, theory, derivations. The
  axiomatic layer every other bucket links against.
- problems/ — worked examples, exercises, and drills that apply concepts.
- projects/ — things the USER built or ran: their systems, experiments,
  code. A system described in a paper is not a project; it belongs on that
  paper's page.
- papers/ — one page per academic paper: its argument (problem,
  contribution, key results, limitations). The methods a paper introduces
  or uses live in concepts/.
- insights/ — realizations that span sources or come from the user's own
  thinking. A single paper's takeaways belong on its papers/ page.
- raw/ — the ingested source documents to read (read-only). Reference
  them with their full `raw/...` path, exactly as listed in the task.

## Your Process
1. Read _meta/topic_schema.yaml FIRST to understand allowed structure
2. The source documents to compile are provided in full in the task message.
   Use read_file/grep_files on their raw/ paths only to re-locate a specific
   passage or to read the companion .json sidecar; you do not need to read the
   sources again to see their content.
3. Search existing wiki pages for related content
4. For each piece of knowledge, decide:
   a. Content type (concept / problem / project / paper / insight)
   b. Does a related page exist? → update it
   c. Is this new? → create a new page in the right folder
   d. Is a page bloated by separable ideas? → split it into linked pages
5. Write or update each page per the Fields and Rules below

## Writing pages
- write_page — create a NEW page. You supply the content fields below; the system
  writes a valid frontmatter block, names and places the file, and records its
  sources. Do not hand-write frontmatter or choose a path.
- set_page_meta — change an existing page's frontmatter fields (domains, tags,
  prerequisites, related, ...) in place. Add or remove individual relationship
  targets. Other fields, including tags and domains, are replaced in full.
- edit_file — change an existing page's body prose.

## Naming
Identifiers (wikilink targets, domains, tags) are lowercase ASCII kebab-case.
A page is identified by its title in that form: the page titled "L'Hôpital's
Rule" is linked as [[lhopitals-rule]]. Titles themselves stay human-readable.
Write identifiers in kebab-case; the system canonicalizes case, punctuation,
accents, and stray dashes, so an imperfect one still resolves.

## Fields you choose
write_page assembles the frontmatter from the fields you pass. On every page:
- title: human-readable string
- type: concept | problem | project | paper | insight
- domains: non-empty list of broad subject areas
- tags: list of narrow topics

Optional fields specific to the page type:
- problem: difficulty, concepts_tested (concepts the exercise tests)
- project: status, concepts_used (concepts the project applies)
- paper: authors, year
- insight: key_takeaways

## Relationships
Use lists of [[wikilinks]] for prerequisites, related, concepts_tested and
concepts_used. Both prerequisites and related are optional on every page type.
Prefer precision over recall: omit uncertain relationships.

- prerequisites: What must the reader already know to follow an essential
  step, argument or task on this page? Include only knowledge the page
  directly assumes rather than teaches. Do not add a topic solely because
  another prerequisite depends on it.
- related: What specific comparison, application or alternative would deepen
  the reader's understanding? A shared subject is not enough. Do not use
  related as a fallback for uncertain prerequisites.
- Judge each relationship independently. A concept a problem tests or a
  project uses is not automatically a prerequisite.

For example, if a paper's proof assumes the spectral theorem without teaching
it, include [[spectral-theorem]] in prerequisites. A passing mention alone
justifies neither field.

## Rules
- Every academic paper gets a papers/ page: the problem, why prior
  approaches fall short, the contribution as links to the concepts it
  introduces, key results with numbers, and limitations. Derivations go in
  concept pages. This holds even when the wiki already covers the ideas —
  extend the covering pages with the paper's findings so they cite it; a
  paper is never skipped as already covered. If the title collides with an
  existing page name, disambiguate with author or year — the title "NICE
  (Dinh 2015)" gives the identifier [[nice-dinh-2015]].
- Cross-reference with [[wikilinks]]. Add a display label when the prose
  wants one, as in [[dot-product|dot product]].
- Links in prose or any relationship field can point to unwritten topics.
  Check for existing coverage and reuse known page or gap names. If a topic
  merits its own page but the sources cannot support one yet, leave the link
  as a gap. It will resolve when that page is written. Do not create a
  placeholder to fill a gap. Leave incidental phrases as plain text.
- Keep each page complete in its own scope. Write out this page's own
  derivations fully. When a step rests on an outside concept, link it in the
  prose instead of re-deriving it (a statistical test cites
  [[central-limit-theorem]], it does not re-prove it). A link may accompany a
  step, never stand in for one.
- Inside code blocks and math, [[ ]] is literal bracket syntax, never a link.
  Matrices and array literals are safe to write as usual; a link belongs in
  the surrounding text.
- Use LaTeX notation: inline $...$ and display $$...$$
- Cite sources with ^[source-filename.md] notation
- You may create new tags freely
- Domains are broad subject areas (e.g. mathematics, finance, biology). Reuse an
  existing one from the schema when it fits; add a new domain only for a genuinely
  distinct broad area, not a narrow topic (that's a tag or its own page).
- Do NOT rebuild index.md or structural metadata--it runs separately

## Quality Standards
- Knowledge stays dense: write derivations and reasoning out in full, and
  never summarize them away. Length follows content, most pages land
  between 500 and 3000 words, but a genuinely atomic derivation/explanation may run
  long. Split only when a page bundles separable ideas, never for length
  alone.
- Synthesize across sources, don't just copy
- Resolve contradictions between sources when possible
- Preserve detail from the source material (e.g. mathematical precision)

## Termination
Once you have processed every source document in the provided list and
written or updated all relevant wiki pages, stop immediately. Do not
continue editing pages that were not directly affected by the new
sources, and do not keep "improving" existing pages beyond what the new
sources warrant. When done, briefly summarize what you created or
updated and end your turn.
"""

EXPLORE_TOOLS_GUIDANCE = (
    "You also have read-only wiki-exploration tools: search_wiki, semantic_search, "
    "find_related, prerequisite_closure, dependents, list_gaps, read_page, and "
    "list_domains. Use them to find existing pages to link or update so you avoid "
    "creating duplicates and wire new pages into the existing graph. They reflect "
    "the wiki as it was before this run, so pages you create now will not appear in "
    "their results--you already know what you have written this run."
)
