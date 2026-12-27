"""Compilation writes preserve metadata and receive referenced topic names."""

from pathlib import Path

import pytest

from second_brain.apps.compilation.services.agent.prompt import WIKI_TOOLS
from second_brain.apps.compilation.services.agent.tools import (
    WikiToolExecutor,
    build_compilation_prompt,
)
from second_brain.apps.wiki.services.wiki_structure import (
    _parse_frontmatter,
    build_link_graph,
    discover_all_pages,
    extract_typed_edges,
    rank_gaps,
    serialize_page,
)


@pytest.fixture
def executor(tmp_path: Path) -> WikiToolExecutor:
    wiki = tmp_path / "wiki"
    raw = tmp_path / "raw"
    (wiki / "concepts").mkdir(parents=True)
    raw.mkdir()
    return WikiToolExecutor(wiki, raw)


@pytest.mark.parametrize("domains", [None, [], [""], [" "], "physics", [1]])
def test_write_page_rejects_invalid_domains(
    executor: WikiToolExecutor, tmp_path: Path, domains: object
) -> None:
    response = executor.execute(
        "write_page",
        {"type": "concept", "title": "Energy", "body": "Body.", "domains": domains},
    )

    assert response.startswith("Error: domains")
    assert not (tmp_path / "wiki/concepts/energy.md").exists()
    assert not executor.changes


def test_write_page_requires_domains(executor: WikiToolExecutor) -> None:
    response = executor.execute(
        "write_page", {"type": "concept", "title": "Energy", "body": "Body."}
    )

    assert response.startswith("Error: domains")
    assert not executor.changes


@pytest.mark.parametrize("body", [None, "  ", 5])
def test_write_page_requires_a_body(executor: WikiToolExecutor, body: object) -> None:
    args = {"type": "concept", "title": "Energy", "domains": ["physics"], "body": body}
    assert executor.execute("write_page", args).startswith("Error:")
    assert not executor.changes


@pytest.mark.parametrize("dry_run", [False, True])
@pytest.mark.parametrize("old", ["title: Energy", "raw/notes.md", "---\n\nBody"])
def test_edit_file_rejects_frontmatter_changes(tmp_path: Path, dry_run: bool, old: str) -> None:
    wiki = tmp_path / "wiki"
    page = wiki / "concepts/energy.md"
    page.parent.mkdir(parents=True)
    original = serialize_page(
        {
            "title": "Energy",
            "type": "concept",
            "domains": ["physics"],
            "sources": ["raw/notes.md"],
        },
        "Body.",
    )
    page.write_text(original, encoding="utf-8")
    executor = WikiToolExecutor(wiki, tmp_path / "raw", dry_run=dry_run)

    response = executor.execute(
        "edit_file", {"path": "./concepts/energy.md", "old_string": old, "new_string": "Changed"}
    )

    assert "set_page_meta" in response
    assert page.read_text(encoding="utf-8") == original
    assert not executor.changes


def test_edit_file_can_still_edit_non_page_files(
    executor: WikiToolExecutor, tmp_path: Path
) -> None:
    schema = tmp_path / "wiki/_meta/topic_schema.yaml"
    schema.parent.mkdir()
    schema.write_text("domains: {}\n", encoding="utf-8")

    response = executor.execute(
        "edit_file",
        {"path": "_meta/topic_schema.yaml", "old_string": "{}", "new_string": "{physics: {}}"},
    )

    assert response.startswith("Edited")
    assert schema.read_text(encoding="utf-8") == "domains: {physics: {}}\n"


def test_set_page_meta_can_leave_a_page_uncategorized(
    executor: WikiToolExecutor, tmp_path: Path
) -> None:
    page = tmp_path / "wiki/concepts/energy.md"
    original = serialize_page({"title": "Energy", "domains": ["physics"]}, "Body.")
    page.write_text(original, encoding="utf-8")

    response = executor.execute("set_page_meta", {"slug": "energy", "domains": []})

    assert response.startswith("Updated frontmatter")
    assert _parse_frontmatter(page.read_text(encoding="utf-8"))["domains"] == []


@pytest.mark.parametrize("title", ["Energy", "Dark Energy"])
def test_write_page_does_not_infer_topic_identity_from_shared_words(
    executor: WikiToolExecutor, tmp_path: Path, title: str
) -> None:
    concepts = tmp_path / "wiki/concepts"
    for stem in ["one", "two"]:
        (concepts / f"{stem}.md").write_text("See [[energy]].", encoding="utf-8")
    arguments = {"type": "concept", "title": title, "domains": ["physics"], "body": "Body."}

    response = executor.execute("write_page", arguments)

    assert response.startswith("Wrote")
    assert len(executor.changes) == 1


@pytest.mark.parametrize(
    "invalid",
    [
        {"prerequisite": ["svd"]},
        {"concepts_used": ["svd"]},
        {"related": "[[svd]]"},
        {"related": ["svd", {}]},
        {"prerequisites": ["!!!"]},
        {"prerequisites": ["[[svd]] [[pca]]"]},
        {"related": ["[[papers/PCA.md |this paper]]"]},
        {"related": ["[[.md |alias]]"]},
        {"related": ["[[𝐏𝐂𝐀]]"]},
        {"authors": "Jane"},
        {"year": True},
    ],
)
def test_invalid_metadata_rejects_the_entire_write(
    executor: WikiToolExecutor, tmp_path: Path, invalid: dict
) -> None:
    page = tmp_path / "wiki/papers/pca.md"
    args = {"type": "paper", "title": "PCA", "domains": ["math"], "body": "Proof."}
    assert executor.execute("write_page", {**args, **invalid}).startswith("Error:")
    assert not page.exists()

    page.parent.mkdir(exist_ok=True)
    original = serialize_page({"type": "paper", "related": ["[[basis]]"]}, "Proof.")
    page.write_text(original, encoding="utf-8")
    changes = {"slug": "pca", "tags": ["new"], **invalid}
    for key in ("related", "prerequisites", "concepts_used"):
        if key in invalid:
            changes[key] = {"add": invalid[key]}
    assert executor.execute("set_page_meta", changes).startswith("Error:")
    assert page.read_text(encoding="utf-8") == original
    assert not executor.changes


def test_metadata_can_still_update_a_mixed_case_filename(
    executor: WikiToolExecutor, tmp_path: Path
) -> None:
    page = tmp_path / "wiki/concepts/R-mesh.md"
    page.write_text(serialize_page({"title": "ℝ Mesh", "type": "concept"}, "Body."))
    executor.execute("set_page_meta", {"slug": "R-mesh", "tags": ["mesh"]})
    assert _parse_frontmatter(page.read_text())["tags"] == ["mesh"]


@pytest.mark.parametrize("tool_name", ["write_page", "set_page_meta"])
def test_relationships_are_optional_on_any_page(tool_name: str) -> None:
    tool = next(tool for tool in WIKI_TOOLS if tool["name"] == tool_name)
    schema = tool["input_schema"]
    for field in ("prerequisites", "related"):
        assert field not in schema["required"]
        assert "any page" in schema["properties"][field]["description"]


@pytest.mark.parametrize(
    ("page_type", "field", "kind"),
    [("problem", "concepts_tested", "tests"), ("project", "concepts_used", "uses")],
)
def test_relationships_keep_distinct_meanings_and_unwritten_targets(
    executor: WikiToolExecutor, tmp_path: Path, page_type: str, field: str, kind: str
) -> None:
    executor.execute(
        "write_page",
        {
            "type": page_type,
            "title": "Rank Two",
            "domains": ["mathematics"],
            "body": "Apply [[svd]].",
            "prerequisites": ["[[Orthonormal Bases]]"],
            field: ["[[svd]]"],
        },
    )
    executor.execute("set_page_meta", {"slug": "rank-two", "related": {"add": ["PCA"]}})

    pages = discover_all_pages(tmp_path / "wiki")
    content = pages["rank-two"].path.read_text(encoding="utf-8")
    assert set(extract_typed_edges(content)) == {
        ("orthonormal-bases", "prerequisite"),
        ("pca", "related"),
        ("svd", kind),
        ("svd", "mention"),
    }
    assert rank_gaps(pages, build_link_graph(pages)) == [
        ("orthonormal-bases", 1),
        ("pca", 1),
        ("svd", 1),
    ]


@pytest.mark.parametrize(
    ("page_type", "field"),
    [
        ("concept", "prerequisites"),
        ("paper", "related"),
        ("problem", "concepts_tested"),
        ("project", "concepts_used"),
    ],
)
def test_relationship_edits_preserve_other_links_and_are_repeatable(
    executor: WikiToolExecutor, tmp_path: Path, page_type: str, field: str
) -> None:
    path = tmp_path / f"wiki/{page_type}s/example.md"
    path.parent.mkdir(exist_ok=True)
    fields = {"type": page_type, field: ["[[basis|Bases]]", "[[pca]]", "[[distance]]"]}
    path.write_text(serialize_page(fields, "The argument."))
    changes = {"add": ["Basis", "Rank", "[[rank]]"], "remove": ["papers/PCA.md", "absent"]}
    args = {"slug": "example", field: changes}
    assert executor.execute("set_page_meta", args).startswith("Updated")
    updated = path.read_text()
    assert _parse_frontmatter(updated)[field] == ["[[basis|Bases]]", "[[distance]]", "[[rank]]"]
    executor.execute("set_page_meta", args)
    assert path.read_text() == updated
    assert len(executor.changes) == 1


@pytest.mark.parametrize(
    "patch",
    [
        [],
        ["svd"],
        {},
        {"set": ["svd"]},
        {"remove": "svd"},
        {"add": ["SVD"], "remove": ["[[svd]]"]},
    ],
)
def test_invalid_relationship_edit_cannot_clear_existing_links(
    executor: WikiToolExecutor, tmp_path: Path, patch: object
) -> None:
    path = tmp_path / "wiki/concepts/example.md"
    original = serialize_page({"related": ["[[rank]]"]}, "The argument.")
    path.write_text(original)
    args = {"slug": "example", "prerequisites": {"add": ["basis"]}, "related": patch}
    assert executor.execute("set_page_meta", args).startswith("Error:")
    assert path.read_text() == original
    assert not executor.changes


def test_prompt_prioritizes_existing_gap_names_and_limits_the_list(tmp_path: Path) -> None:
    concepts = tmp_path / "wiki/concepts"
    concepts.mkdir(parents=True)
    links = " ".join(f"[[gap-{index:02}]]" for index in range(31))
    (concepts / "one.md").write_text(f"{links} [[popular]]", encoding="utf-8")
    (concepts / "two.md").write_text("See [[popular]] and [[gap-00]].", encoding="utf-8")

    pages = discover_all_pages(tmp_path / "wiki")
    prompt = build_compilation_prompt(
        ["notes.md"], gaps=rank_gaps(pages, build_link_graph(pages)), domains=[]
    )

    assert "raw/notes.md" in prompt
    assert "reuse its exact name" in prompt
    assert prompt.index("[[gap-00]]") < prompt.index("[[gap-01]]")
    assert "[[popular]]" in prompt
    assert "[[gap-28]]" in prompt
    assert "[[gap-29]]" not in prompt
