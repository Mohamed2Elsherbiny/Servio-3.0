# Manuscript scaffold

`main.tex` is a venue-neutral LaTeX article scaffold. It is not an official
publisher or conference template. No target venue has been selected.

The manuscript is a draft, not a complete or submitted preprint. Replace every
placeholder with author-reviewed text and evidence before submission or public
release. In particular, the external-benchmark evaluation is not yet complete;
the current repository results use synthetic fixtures and local mock transports.

The source identifies the author as provided by the project owner. Review any
venue-specific requirements for acknowledgments, author identifiers, and metadata
before submission. The paper's publication license has not been selected; the
repository's MIT license is for the original software code and does not settle
manuscript or dataset licensing.

Compile locally with a TeX Live installation:

```bash
pdflatex -interaction=nonstopmode -halt-on-error main.tex
bibtex main
pdflatex -interaction=nonstopmode -halt-on-error main.tex
pdflatex -interaction=nonstopmode -halt-on-error main.tex
```

Do not commit a generated PDF until its visible content and PDF metadata have
been reviewed. The PDF has not been generated or tested in this checkout.