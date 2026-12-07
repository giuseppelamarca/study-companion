# PDF.js, vendored

The saved-copy viewer (`../../copy.html`) and studying PDFs use PDF.js from Mozilla, copied
here so nothing is loaded from a CDN at run time and the extension's default content
security policy stays as it is.

- Package: `pdfjs-dist` 4.10.38 (npm), Apache License 2.0 (`LICENSE`)
- Tarball sha256: `1011b38553532d7078c59f26b15a471f8dae00f101b60e2add9b8511737a1ce0`
- Files kept: `build/pdf.min.mjs`, `build/pdf.worker.min.mjs`, `standard_fonts/` (for PDFs
  that use the standard fonts without embedding them) and `cmaps/` (for CJK text). Nothing
  else from the package is used.

To update, with Docker (the host has no Node):

```bash
docker run --rm -v "$PWD":/w -w /w node:22-alpine npm pack pdfjs-dist@<version>
```

then unpack the tarball in an empty folder, check its sha256, and copy the same files over.
