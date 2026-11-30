"""Import/conversion tools must stay cold until they are used."""

import os
from pathlib import Path
import subprocess
import sys


def test_mihomo_startup_does_not_load_importers_or_xray_subscriptions(tmp_path):
    env = dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[1] / "xkeen-ui"),
               XKEEN_UI_STATE_DIR=str(tmp_path), MIHOMO_ROOT=str(tmp_path / "mihomo"))
    probe = subprocess.run([sys.executable, "-c", """
import sys
import routes.mihomo
import services.mihomo_subscriptions
for name in ('services.mihomo_node_import', 'services.amnezia_premium',
             'services.mihomo_xray_json', 'services.xray_subscriptions'):
    assert name not in sys.modules, name
"""], env=env, capture_output=True, text=True, timeout=20)
    assert probe.returncode == 0, probe.stderr
