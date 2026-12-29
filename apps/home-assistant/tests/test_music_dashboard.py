"""Exercise the declarative dashboard registration and native player targets."""

from pathlib import Path
import unittest

import yaml


APP = Path(__file__).resolve().parents[1]


class ConfigLoader(yaml.SafeLoader):
    pass


ConfigLoader.add_constructor('!include', lambda loader, node: loader.construct_scalar(node))


def load(path):
    return yaml.load((APP / path).read_text(), Loader=ConfigLoader)


def cards(dashboard):
    return [
        card
        for view in dashboard['views']
        for section in view['sections']
        for card in section['cards']
    ]


class MusicDashboardTests(unittest.TestCase):
    def test_dashboard_registered_mounted_and_generated(self):
        name = 'music-dashboard.yaml'
        entry = load('config/configuration.yaml')['lovelace']['dashboards']['homelab-music']
        self.assertEqual(entry['mode'], 'yaml')
        self.assertTrue(entry['show_in_sidebar'])
        self.assertEqual(entry['filename'], f'dashboards/{name}')
        generator = load('kustomization.yaml')['configMapGenerator'][0]
        self.assertIn(f'{name}=config/dashboards/{name}', generator['files'])
        deployment = load('deployment.yaml')
        spec = deployment['spec']['template']['spec']
        container = next(c for c in spec['containers'] if c['name'] == 'home-assistant')
        self.assertIn(
            {'name': 'default-config', 'mountPath': '/config/dashboards', 'readOnly': True},
            container['volumeMounts'],
        )

    def test_music_cards_use_verified_playback_entities(self):
        music = cards(load('config/dashboards/music-dashboard.yaml'))
        players = {card['entity'] for card in music if card['type'] == 'media-control'}
        self.assertEqual(players, {
            'media_player.living_room_living_room_tv',
            'media_player.shield_3',
        })
        shield_controls = [
            entity['entity']
            for card in music if card['type'] == 'entities'
            for entity in card['entities'] if 'shield' in entity['entity']
        ]
        self.assertCountEqual(shield_controls, [
            'switch.shield_autoplay',
            'switch.shield_crossfade',
            'button.shield_favorite_current_song',
        ])
        self.assertNotIn('shed_shield', str(music))
        embed, = [card for card in music if card['type'] == 'iframe']
        self.assertEqual(embed['url'], 'https://koito.cooked.beer/listens?period=all_time')
        self.assertFalse(embed.get('disable_sandbox', False))
        self.assertFalse(embed.get('allow_open_top_navigation', False))
        self.assertTrue(any(
            card['type'] == 'markdown' and embed['url'] in card['content']
            for card in music
        ))

    def test_home_contains_no_legacy_music_cards(self):
        home = load('config/dashboards/home-dashboard.yaml')
        self.assertEqual([view['path'] for view in home['views']], ['home', 'air-conditioning'])
        for card in cards(home):
            self.assertNotEqual(card['type'], 'media-control')
            self.assertNotIn('sensor.lastfm_rovbot', str(card))


if __name__ == '__main__':
    unittest.main()
