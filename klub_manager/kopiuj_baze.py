import os
import sqlite3

source = "/data/klub_manager.db"
destination = "/share/klub_manager_przed_importem.db"

if not os.path.exists(source):
    print("BLAD: Nie znaleziono bazy:", source)
    raise SystemExit(1)

with sqlite3.connect(source) as src:
    with sqlite3.connect(destination) as dst:
        src.backup(dst)

print("KOPIA UTWORZONA:", destination)
print("ROZMIAR:", os.path.getsize(destination), "bajtow")
