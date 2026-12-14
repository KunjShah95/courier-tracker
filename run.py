"""Run:  python run.py            (http://127.0.0.1:8765)
or: uvicorn courier_tracker.app:app --port 8765
"""

import uvicorn

if __name__ == "__main__":
    uvicorn.run("courier_tracker.app:app", host="127.0.0.1", port=8765, reload=False)
