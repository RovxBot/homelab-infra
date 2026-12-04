import json
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]


class KoitoRetirementTests(unittest.TestCase):
    def test_app_and_separate_claims_remain_without_bridge(self):
        app = ROOT / 'apps/koito'
        manifests = yaml.safe_load((app / 'kustomization.yaml').read_text())
        self.assertNotIn('configMapGenerator', manifests)
        self.assertIn('../../secrets/koito.enc.yaml', manifests['resources'])
        names = {}
        for name in manifests['resources']:
            if name.startswith('..'):
                continue
            for obj in yaml.safe_load_all((app / name).read_text()):
                names.setdefault(obj['kind'], set()).add(obj['metadata']['name'])
        self.assertEqual(names['Deployment'], {'koito'})
        self.assertEqual(names['Service'], {'koito-web'})
        self.assertEqual(names['NetworkPolicy'], {'koito-ingress'})
        self.assertEqual(names['PersistentVolumeClaim'], {'koito-data', 'koito-lastfm-bridge-data'})

    def test_bridge_is_not_monitored_or_assessed(self):
        release = yaml.safe_load((ROOT / 'infra/observability/gatus-helmrelease.yaml').read_text())
        endpoints = {entry['name'] for entry in release['spec']['values']['config']['endpoints']}
        self.assertIn('koito', endpoints)
        self.assertNotIn('koito-lastfm-bridge', endpoints)
        config = json.loads((ROOT / 'infra/kubescape/recurring/config.json').read_text())
        self.assertNotIn('koito/deployment-koito-lastfm-bridge', config['postureWorkloads'])
        self.assertNotIn('koito/Deployment/koito-lastfm-bridge/multi-scrobbler',
                         {entry['identity'] for entry in config['targets']})
