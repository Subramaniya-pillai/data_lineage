# SQL to Data Lineage Documentation Generator

This is a simple Streamlit app that parses Oracle-style `CREATE TABLE ... AS SELECT ...` SQL and generates column-level data lineage documentation in Excel format.

## Running locally

1. Create a virtual environment (optional but recommended).
2. Install dependencies:

```bash
pip install -r requirements.txt
```

3. Run the app:

```bash
streamlit run app.py
```

## Deploying to Streamlit Community Cloud

1. Push this project to a GitHub repository (for example, `d-data-lineage`).
2. Go to Streamlit Community Cloud and create a new app.
3. Point it at your GitHub repo and select:
   - **Main file path**: `app.py`
4. Streamlit Cloud will automatically install dependencies from `requirements.txt` and run the app.



https://datalineagegit.streamlit.app/
