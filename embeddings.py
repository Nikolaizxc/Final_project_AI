import os
import numpy as np
from dotenv import load_dotenv
from google import genai
from google.genai import types

load_dotenv()
API_KEY = os.getenv("API_TOKEN")
if not API_KEY:
    raise RuntimeError("Нет GEMINI_API_KEY в .env")


class blob_error(Exception):
    type = """type given from_blob is not blob"""

client = genai.Client(api_key=API_KEY)


def _to_unit(values: list[float]) -> np.ndarray:
    arr = np.array(values, dtype=np.float32)
    return arr / (np.linalg.norm(arr) + 1e-12) 

def embedd_query(query: str):
    q_res = client.models.embed_content(
        model="gemini-embedding-001",
        contents=query,
        config=types.EmbedContentConfig(
            task_type="RETRIEVAL_QUERY",
            output_dimensionality=768,
        ),
    )
    return _to_unit(q_res.embeddings[0].values) 



def embedd_document(query: str):
    q_res = client.models.embed_content(
        model="gemini-embedding-001",
        contents=query,
        config=types.EmbedContentConfig(
            task_type="RETRIEVAL_DOCUMENT",
            output_dimensionality=768,
        ),
    )
    return _to_unit(q_res.embeddings[0].values) 
def to_blob(vec: np.ndarray) -> bytes:
    return np.asarray(vec, dtype=np.float32).tobytes()     


def from_blob(blob: bytes) -> np.ndarray:
    try:

        return np.frombuffer(blob, dtype=np.float32)
    except:
        raise blob_error("wrong format")
if __name__ == "__main__":
   print(from_blob("asda"))
   print(embedd_query("hello, wolrd").embeddings[0].values)
