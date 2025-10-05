# PDF Numeric Extractor

A Python tool for extracting numerical data from PDF documents with context and confidence scoring. The tool uses multiple extraction strategies including table detection, inline number parsing, and optional OCR fallback.

## Features

- **Multi-strategy extraction**: Per-page table-first extraction using pdfplumber, with graceful Camelot fallback for vector tables
- **Context detection**: Currency and scale detection from nearby headers (e.g., "(in millions)")
- **Robust parsing**: Handles accounting negatives, percentages, and various number formats
- **Traceability**: Includes page number, bounding box, header context, table ID, and original string
- **Confidence scoring**: Provides confidence levels for each extraction
- **Multiple output formats**: CSV and JSONL support
- **Optional OCR**: Fallback OCR support for scanned documents (requires pytesseract + poppler)

## Prerequisites

- Python 3.8 or higher
- For OCR functionality: `tesseract` and `poppler-utils` system packages

### Installing System Dependencies (macOS)

```bash
# Install tesseract and poppler
brew install tesseract poppler
```

### Installing System Dependencies (Ubuntu/Debian)

```bash
# Install tesseract and poppler
sudo apt-get update
sudo apt-get install tesseract-ocr poppler-utils
```

## Setup and Installation

### 1. Clone or Download the Project

```bash
# If using git
git clone <repository-url>
cd conductor

# Or if you have the files locally, navigate to the project directory
cd /path/to/conductor
```

### 2. Create a Virtual Environment

```bash
# Create virtual environment
python3 -m venv myenv

# Activate virtual environment
# On macOS/Linux:
source myenv/bin/activate

# On Windows:
myenv\Scripts\activate
```

### 3. Install Dependencies

```bash
# Install required packages
pip install -r requirements.txt
```

## Usage

### Basic Usage

```bash
# Extract numbers to JSONL
python extract_pdf_numbers.py input.pdf --out output.jsonl

# Extract numbers to CSV
python extract_pdf_numbers.py input.pdf --out output.csv
```

### Example with the included PDF

```bash
# Extract from the Air Force Working Capital Fund PDF
python extract_pdf_numbers.py "FY25 Air Force Working Capital Fund.pdf" --out extracted_data.jsonl
```

### Output Format

The tool extracts the following information for each number found:

- `metric`: Description of what the number represents
- `value_raw`: Original text as found in the PDF
- `value_scaled`: Numeric value with scale applied (e.g., millions converted to actual numbers)
- `unit`: Unit of measurement detected
- `currency`: Currency symbol or code detected
- `scale`: Scale factor applied (e.g., 1e6 for millions)
- `page`: Page number where the number was found
- `bbox`: Bounding box coordinates (x0, y0, x1, y1)
- `header_context`: Text context from headers above the number
- `table_id`: Identifier for the table containing the number
- `source_text`: Full text line containing the number
- `confidence`: Confidence score (0.0 to 1.0)
- `strategy`: Extraction method used ("table" or "inline")

## Deactivating the Virtual Environment

When you're done working on the project:

```bash
deactivate
```

## Troubleshooting

### Common Issues

1. **Import errors for optional dependencies**: The tool gracefully handles missing optional dependencies. If you need OCR functionality, ensure `tesseract` is installed system-wide.

2. **PDF parsing errors**: Some PDFs may have complex layouts. The tool tries multiple extraction strategies automatically.

3. **Memory issues with large PDFs**: For very large PDFs, consider processing specific page ranges by modifying the code.

### Getting Help

If you encounter issues:

1. Ensure all dependencies are properly installed
2. Check that your PDF is not password-protected
3. Verify that `tesseract` is installed if using OCR features
4. Check the console output for specific error messages

## Project Structure

```
conductor/
├── extract_pdf_numbers.py    # Main extraction script
├── requirements.txt         # Python dependencies
├── README.md              # This file
├── myenv/                 # Virtual environment (created during setup)
└── FY25 Air Force Working Capital Fund.pdf  # Example PDF
```

## License

This project is provided as-is for interview purposes.
