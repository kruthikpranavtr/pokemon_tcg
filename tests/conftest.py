"""Tests use a throw-away database, never the one with real accounts and collections."""
import os
import tempfile

os.environ["POKEMON_TCG_DB"] = os.path.join(tempfile.mkdtemp(prefix="pokemon-tcg-test-"), "test.db")
