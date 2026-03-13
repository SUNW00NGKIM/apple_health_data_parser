# pip install langchain-ollama psycopg2-binary pandas

import pandas as pd
import psycopg2
from langchain_ollama import OllamaEmbeddings

# ─── Config ──────────────────────────────────────────────────────────────────
CSV_FILE = "word_embedding.csv"  # CSV with 'word' and 'definition' columns

DB_CONFIG = {
    "host":     "database-1.cxcq0i6wkzwt.us-east-2.rds.amazonaws.com",
    "port":     5432,
    "dbname":   "postgres",
    "user":     "postgres",
    "password": "mGlaFSTlnHSugdZnKlZK",
}

embedder = OllamaEmbeddings(model="embeddinggemma", base_url="http://localhost:11434")

# ─── Load CSV ────────────────────────────────────────────────────────────────
df = pd.read_csv(CSV_FILE)
print(f"Loaded {len(df)} words")

# ─── Setup DB ────────────────────────────────────────────────────────────────
conn = psycopg2.connect(**DB_CONFIG)
cur = conn.cursor()

# Get embedding dimension
sample = embedder.embed_query("test")
dim = len(sample)
print(f"Embedding dimension: {dim}")

cur.execute("CREATE EXTENSION IF NOT EXISTS vector;")
cur.execute(f"""
    CREATE TABLE IF NOT EXISTS word_dictionary (
        id          SERIAL PRIMARY KEY,
        word        TEXT UNIQUE NOT NULL,
        definition  TEXT,
        embedding   vector({dim})
    );
""")
conn.commit()

# ─── Embed & Insert ─────────────────────────────────────────────────────────
for i, row in df.iterrows():
    word = str(row["word"]).strip()
    definition = str(row.get("definition", "")).strip()

    text = f"{word}: {definition}" if definition else word
    embedding = embedder.embed_query(text)
    vec_str = "[" + ",".join(str(v) for v in embedding) + "]"

    cur.execute("""
        INSERT INTO word_dictionary (word, definition, embedding)
        VALUES (%s, %s, %s::vector)
        ON CONFLICT (word) DO UPDATE
            SET definition = EXCLUDED.definition,
                embedding  = EXCLUDED.embedding;
    """, (word, definition, vec_str))

    if (i + 1) % 50 == 0:
        conn.commit()
        print(f"  {i + 1} / {len(df)} done")

conn.commit()
cur.close()
conn.close()
print(f"Done! {len(df)} words stored.")