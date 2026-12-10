"""Gravação atômica dos arquivos JSON locais (inscrições, previstas)."""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path


def gravar_atomico(caminho: Path, dados: object) -> None:
    """Grava `dados` em `caminho` sem deixar o arquivo pela metade numa interrupção."""
    caminho.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=caminho.parent, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(dados, f, indent=2)
        os.replace(tmp, caminho)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
