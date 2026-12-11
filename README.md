# PDF Combiner

<img src="assets/pdf-combiner.png" alt="PDF Combiner icon" width="96">

![example](example.png)

A private, local web application for merging PDFs in a chosen order. It can add a designed cover page with a table of contents and accurate page ranges for every source document.

## Features

- Drag and drop multiple PDF, PNG and JPG files (each image becomes one page, centered and scaled to fit a letter page in portrait or landscape; phone-photo rotation is respected)
- Reorder documents before combining
- Rename table-of-contents entries
- Select pages from each PDF with Windows printer syntax such as `1-5,7,9,15-20` (blank means all pages)
- Optional cover and multi-page table of contents
- Accurate page ranges that include the generated cover pages
- PDF bookmarks for quick navigation
- Preserves interactive form fields, checkbox values, and their visual states
- Original source page sizes and orientations are preserved
- Automatically repairs many malformed scanner/export PDFs that still open in ordinary viewers
- Files are processed in memory and are not stored by the app

## Redact for AI

The **Redact for AI** tab prepares a PDF to give to an AI model without exposing private details:

- Add words or phrases to black out, or to replace with something neutral (`Jane Doe` → `Person A`)
- Automatic suggestions for emails, SSNs, card numbers (Luhn-checked), phone numbers, IP addresses, account/ID numbers and dates, each with a numbered label such as `[EMAIL 1]`
- Drag boxes on a page to black out signatures, photos or scanned text
- Real removal (PyMuPDF): matched text is deleted from the page content and image pixels under boxes are erased, not just covered
- Always strips document properties/XMP metadata, attachments, comments, links, bookmarks, form data, scripts and thumbnails, then rebuilds the file so no old copy of the content remains
- Optional **Convert pages to images** for scans or when no text layer may survive at all
- After every change the result is reopened and checked: you see whether any chosen item is still in the file, items that were never found, the result pages, and the text an AI would read

## Run locally

The project is built and launched with `./build.sh` from Git Bash (the Local Build Protocol; see the Build section of `CLAUDE.md`):

```bash
./build.sh            # set up .venv and install requirements.txt (uv), check the app, refresh the Start Menu shortcut
./build.sh --launch   # start the app in the background and open it in your browser
./build.sh --stop     # stop the background server
./build.sh --info     # show the environment, shortcut, and whether the app is running
```

The build creates a **PDF Combiner** shortcut in Start > All apps > Dev Tools (search "PDF Combiner"; right-click > Pin to Start once). It starts the app without a console window and opens your browser; clicking it again while the app runs just opens another browser tab. The server keeps running in the background until `./build.sh --stop` or sign-out. Its output goes to `dist/logs/app.log`.

Python 3.10 or newer is required. Without the build tooling (any OS): create a virtual environment, install `requirements.txt` into it, and run `python launcher.py`.

## Test

```bash
.venv/Scripts/python -m unittest discover -s tests -v
```

The upload limit is 500 MB per request and can be changed in `app.py`.
