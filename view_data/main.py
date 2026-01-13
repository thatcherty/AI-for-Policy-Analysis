import os
import sqlite3
import pandas as pd

db_path = "view_data/pebble_documents.sqlite"

print("CWD:", os.getcwd())
print("DB exists:", os.path.exists(db_path))
print("DB size:", os.path.getsize(db_path))

con = sqlite3.connect(db_path)

# Check row count via SQL
count = pd.read_sql("SELECT COUNT(*) AS n FROM documents", con)
print(count)

# Load the row
df = pd.read_sql("SELECT * FROM documents", con)
con.close()

print("df.shape:", df.shape)
print(df.columns.tolist())
print(df.head(1).to_string(index=False))
