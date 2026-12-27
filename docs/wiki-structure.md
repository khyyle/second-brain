# Wiki structure

## Sources and wiki pages

Second Brain saves the Markdown it extracts from each file or conversation as a **source** in `raw/`. The pages in `wiki/` organize that information by topic. One source can contribute to several pages, and one page can draw on several sources.

Suppose your linear algebra notes derive the singular value decomposition (SVD) from the spectral theorem. You later import a paper on principal component analysis (PCA) and notes from your image compression project. The next build could add both applications to the existing page on SVD.

```mermaid
flowchart LR
    subgraph sources["Sources"]
        lecture["Linear algebra notes"]
        paper["Paper on PCA"]
        notes["Image compression notes"]
    end
    subgraph pages["Selected wiki pages"]
        eigen["Eigenvalues and eigenvectors"]
        spectral["Spectral theorem"]
        svd["Singular value decomposition"]
        pca["Principal component analysis"]
        project["Image compression project"]
    end
    lecture --> eigen
    lecture --> spectral
    lecture --> svd
    paper --> spectral
    paper --> svd
    paper --> pca
    notes --> svd
    notes --> project
```

## Page types

You can open `wiki/` as an Obsidian vault or read the Markdown files in any text editor. Each page type has its own folder. During compilation, Second Brain asks the model for additional metadata based on the page type. All pages, however, have optional `prerequisites` and `related` fields.

| Folder | Contents | Example | Type specific fields |
| --- | --- | --- | --- |
| `concepts/` | Definitions, theory, and derivations | Spectral theorem | None |
| `problems/` | Exercises and worked examples | Computing a rank-2 approximation | `difficulty`, `concepts_tested` |
| `projects/` | Systems you build or experiments you run | Image compression with truncated SVD | `status`, `concepts_used` |
| `papers/` | A paper's argument, findings, and limitations | A comparison of algorithms for PCA | `authors`, `year` |
| `insights/` | Your own observations or conclusions drawn across sources | Choosing an image compression rank by analogy with PCA | `key_takeaways` |

## Anatomy of a wiki page

Each page begins with **frontmatter** containing the document's metadata. For a hypothetical page `concepts/singular-value-decomposition.md`, this would look like:

```markdown
---
title: Singular value decomposition
type: concept
domains:
- mathematics
- computer-science
- statistics
tags:
- linear-algebra
prerequisites:
- '[[spectral-theorem]]'
- '[[orthonormal-bases]]'
related:
- '[[low-rank-approximation]]'
sources:
- raw/documents/linear-algebra.md
- raw/documents/pca.md
- raw/documents/image-compression.md
---

# Singular value decomposition

For a column-centered data matrix $X = U\Sigma V^\top$ with $n$ rows,
the sample covariance matrix is

$$
\frac{X^\top X}{n-1} = V\frac{\Sigma^\top\Sigma}{n-1}V^\top.
$$

The columns of $V$ are therefore the principal directions in PCA.

For a grayscale image, retaining the first $k$ terms of the SVD gives
a [[low-rank-approximation|low-rank approximation]] of the pixel matrix.
```

- The index displays the page's `title`. Its `type` determines which folder it belongs to.
- `sources` lists the files used to create or update the page.

<a name="pages-are-a-flat-relational-graph"></a>

## Relationships between pages

A **wikilink** uses the filename without the `.md` extension. For example, `[[spectral-theorem]]` links to `concepts/spectral-theorem.md` from any of the five folders.

A link in the body can simply mention another topic. Links in the frontmatter also tell you how the pages relate to one another.

- Links under `prerequisites` tell you what to read first. For example, a paper might rely on the spectral theorem without explaining it.
- Links under `related` suggest further reading, such as an alternative method for solving the same problem.
- On a problem page, `difficulty` is a text label such as `intermediate`, while `concepts_tested` links to the concepts the exercise tests.
- A project's `concepts_used` links to the concepts the project applies.

Links in the body and all four relationship fields can point to unwritten topics. Second Brain records these as [gaps](#gaps-and-orphans). Links in other metadata, such as `key_takeaways`, don't count toward the graph.

The pages and their links form a **graph**. Each arrow points to the topic being referenced.

```mermaid
flowchart TD
    pca["Principal component<br/>analysis"] -->|prerequisites| spectral["Spectral theorem"]
    pca -->|related| svd["Singular value decomposition"]
    project["Image compression<br/>project"] -->|concepts_used| svd
    project -->|concepts_used| lowrank["Low-rank approximation<br/>(no page yet)"]
    problem["Computing a rank-2<br/>approximation"] -->|concepts_tested| svd
    problem -->|concepts_tested| lowrank
    svd -->|prerequisites| spectral
    svd -->|prerequisites| bases["Orthonormal bases"]
    svd -->|related| lowrank
    spectral -->|prerequisites| eigen["Eigenvalues and<br/>eigenvectors"]
    spectral -->|prerequisites| bases
    style lowrank stroke-dasharray: 5 5
```

In Obsidian, **backlinks** let you follow these relationships in reverse. Open the backlinks on the SVD page to find the PCA page, the image compression project, and the worked problem.

<a name="domains-are-emergent"></a>

## Domains

A **domain** is a broad subject area. Many topics span several subjects, so Second Brain records domains in the frontmatter rather than organizing pages into subject folders. In this example, the SVD page appears under three subjects in the index. All three entries open the same file.

| Page | Domains |
| --- | --- |
| Eigenvalues and eigenvectors | Mathematics |
| Spectral theorem | Mathematics |
| Singular value decomposition | Mathematics, computer science, statistics |
| Principal component analysis | Mathematics, statistics |
| Image compression project | Computer science |

- A new wiki starts with no domains. The model chooses domains based on your sources. Second Brain saves their names in `_meta/topic_schema.yaml` and asks the model to reuse them when they fit.
- `tags` describe narrower topics such as `linear-algebra`. Only domains determine how the index groups pages.
- You can rename, merge, or delete domains without recompiling your sources. If you remove a page's last domain, it appears under **Uncategorized** in the index.

## Gaps and orphans

When a link points to a page that doesn't exist yet, Second Brain records the missing topic as a **gap**. For example, your project notes might show how to truncate the SVD without explaining why the result is optimal in the Frobenius norm for a given rank. Linking to `[[low-rank-approximation]]` records where that explanation would be useful and guides future compilation should the necessary knowledge be ingested.

- In the Overview tab, **Missing topics** ranks gaps by the number of pages that link to them. Three pages reference low-rank approximation: the project, the worked problem, and the SVD page. The links in the SVD page's frontmatter and body count only once.
- During a build, the model sees a list of frequently referenced gaps. If a later source covers low-rank approximation and the model creates `low-rank-approximation.md`, all existing links to it resolve automatically.

To highlight unresolved links in Obsidian, copy [knowledge-gaps.css](obsidian/knowledge-gaps.css) to `wiki/.obsidian/snippets/`. Under **Settings → Appearance → CSS snippets**, reload the list and enable **knowledge-gaps**. The dashed underline disappears when Obsidian finds the note. Obsidian can resolve a note anywhere in the vault, including an empty file at the root. Second Brain only counts pages in the five content folders.

An **orphan** is a page that no other content page links to. In the graph above, the image compression project links to two concepts, but no arrows point to the project. It appears under **Unlinked pages** in Overview. You can still find it through search or the index.

## Generated indexes

Second Brain updates the Markdown files in `wiki/_views/` after each build.

| File | Contents |
| --- | --- |
| `index.md` | All pages grouped by domain |
| `domains/<domain>.md` | Pages in a subject area grouped by type |
| `gaps.md` | Missing topics in alphabetical order |
| `recently-updated.md` | The 30 most recently modified pages |
