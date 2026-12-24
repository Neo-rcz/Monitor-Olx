from pathlib import Path
import unittest
from unittest.mock import patch

import yaml

from config import carregar_config


class TestExamples(unittest.TestCase):
    def test_public_examples(self):
        """Os exemplos carregam com dados fictícios."""
        examples = Path(__file__).resolve().parents[1] / "examples"
        for name in ("hardware", "config"):
            path = examples / f"{name}.exemplo.yaml"
            with self.subTest(example=name):
                discord = yaml.safe_load(path.read_text(encoding="utf-8"))["notificacoes"]["discord"]
                env = {}
                for group, prefix in (("canais", "WEBHOOK"), ("cargos", "CARGO")):
                    for alias, value in discord[group].items():
                        self.assertEqual(value, "")
                        key = alias.upper().replace("-", "_")
                        credential = f"https://discord.com/api/webhooks/{len(env) + 1}/ficticio" if group == "canais" else "1"
                        env[f"OLX_DISCORD_{prefix}_{key}"] = credential
                with patch.dict("os.environ", env, clear=True):
                    self.assertTrue(carregar_config(path).buscas)
