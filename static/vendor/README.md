# Scripts from other projects

The site serves these copies. It does not load scripts from a public CDN,
because a bad release there can run on the login page.

Two scripts of Cloudflare stay on the servers of Cloudflare: Turnstile and Web
Analytics. Cloudflare changes them, and a copy stops working.

`package.json` in the repository root gives the version of each copy. The site
does not install from that file. Dependabot and `.github/workflows/audit.yml`
read it to find known vulnerabilities. `tests/web/test_vendored_scripts.py`
fails if a copy and its version do not agree.

## Update a script

1. Select a version that is at least one week old. Most stolen releases are
   found within days.
2. Change the version in `package.json`.
3. Copy `package.json` to an empty directory outside the repository.
4. Run `npm install --ignore-scripts --omit=optional` in that directory.
5. Copy the files in the table from `node_modules/`.
6. For pdf.js, change the directory name, `static/js/pdf-viewer.mjs` and
   `templates/search.html`.
7. Open a search page, and read the browser console.

| Copy | Source in `node_modules/` |
|---|---|
| `alpinejs/alpine.min.js` | `alpinejs/dist/cdn.min.js` |
| `htmx/htmx.min.js` | `htmx.org/dist/htmx.min.js` |
| `katex/katex.min.js`, `katex/katex.min.css`, `katex/fonts/` | `katex/dist/` |
| `katex/contrib/auto-render.min.js` | `katex/dist/contrib/` |
| `pdfjs-<version>/pdf.min.mjs`, `pdf.worker.min.mjs` | `pdfjs-dist/build/` |
| `pdfjs-<version>/pdf_viewer.css`, `images/` | `pdfjs-dist/web/` |
