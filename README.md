# An Ontology-Based Intelligent Tutoring System for Calculating Areas of Geometric Shapes

Simple Streamlit-based ITS for geometric shapes area calculation with:
- adaptive question generation,
- topic & difficulty levels,
- step-by-step guides,
- ontology-backed hints (OWL),
- user accounts stored in SQLite,
- attempt logging and basic student statistics.

---

## Quick start

Prerequisites
- Python 3.10+ 
- Git (optional)
- streamlit, owlready2, other Python packages (see below)

Install dependencies (recommended inside a virtualenv):
```bash
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
```

Place files
- Put the ontology file `GeometricShapeITS.owl` in the project root.
- Ensure the OWL filename matches the path in the app (`OWL_PATH` in `app.py`).

Start the app
```bash
streamlit run yetunde.py
```

Open the browser URL printed by Streamlit (usually http://localhost:8501).
