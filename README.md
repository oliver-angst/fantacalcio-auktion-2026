# Fantacalcio auction 2026/27

Live Streamlit board for an 8-manager Classic Fantacalcio auction (500 credits, P → D → C → A).

## Run locally

```
pip install -r requirements.txt
python fantacalcio_auction_analyzer.py
python -m streamlit run auction_app.py
```

## Deploy on Streamlit Community Cloud

1. This repo on GitHub
2. [share.streamlit.io](https://share.streamlit.io) → **New app**
3. Main file: `auction_app.py`
4. Python 3.11+

The board reads `output/player_analysis.csv`. Cloud apps sleep and lose in-memory sales — use **Download auction state** in the sidebar and restore it when you reopen.
