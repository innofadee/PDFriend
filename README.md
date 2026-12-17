# PDFriend

A lightweight desktop GUI tool built with PySide6 and PyMuPDF to sign, write, stamp, reorder/rotate/crop pages, print, and flatten PDFs locally.

## Features

- **Signature & Stamps**: Place transparent PNG signatures (`S`), date stamps (`D`), custom multi-line Unicode text (`T`), check/cross marks, and Traditional Chinese punctuation stamps (`C`).
- **Freehand Pen (`P`)**: Smooth cubic-Bezier vector handwriting with mouse and tablet support, adjustable stroke width and color.
- **Whiteout, Highlight & Crop**: Smart whiteout (`W`) with local background color sampling/eyedropper, highlight (`H`), manual crop (`X`), and automatic black-border cropping for scanned pages.
- **Page Management**: Page thumbnail dock with page reordering (`Alt+Up` / `Alt+Down`), page swapping, 90° rotation, deletion, and inserting additional PDFs.
- **Editing & Export**: Undo/redo (`Ctrl+Z` / `Ctrl+Y`), copy/paste (`Ctrl+C` / `Ctrl+V`), printing (`Ctrl+P`), and flattened PDF export (`Ctrl+S`) with optional full-page rasterization.

## Requirements

- Python >= 3.10
- `PySide6`
- `PyMuPDF`

## Installation & Usage

```bash
pip install -r requirements.txt
python pdfriend.py [file.pdf ...]
```

Or install as a package:

```bash
pip install .
pdfriend [file.pdf ...]
```

### Default Signature Path

PDFriend automatically checks for a preloaded transparent signature PNG at:

1. `~/Sync/Pictures/sign.png`
2. `$XDG_DATA_HOME/pdfriend/sign.png` (or `~/.local/share/pdfriend/sign.png`)

You can also pick any signature image from the toolbar (`簽名圖檔...`).
