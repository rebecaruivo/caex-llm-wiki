"""Deixa o pacote caex importável nos testes, rodando de qualquer pasta."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
