from datetime import date
import inspect
from pathlib import Path
from types import SimpleNamespace

from bddrest import response, status
from mako.lookup import TemplateLookup
from sqlalchemy.exc import SQLAlchemyError

from mahnil.cms.content import fallback_homepage
import mahnil.pages as pages


TEMPLATE_LOOKUP = TemplateLookup(
    directories=[str(Path(__file__).parents[1] / 'mahnil' / 'templates')],
)


def test_home_page(httpreq):
    with httpreq('/'):
        assert status == 200
        assert '<html lang="en">' in response.text
        assert (
            '<title>Mahnil Digital — Creative Marketing Agency · Oman</title>'
            in response.text
        )
        assert (
            '<h1 id="home-title"><span class="hero-title-line '
            'hero-title-line-first">Clear strategy.</span> '
            '<span class="hero-title-line hero-title-line-second">'
            '<span class="hero-title-accent">Distinctive</span> '
            'content.</span></h1>'
            in response.text
        )
        assert (
            'We help businesses in Oman turn ideas into thoughtful '
            'marketing, compelling content, and distinctive visual '
            'experiences.' in response.text
        )
        assert 'Independent thinking, rooted in Oman.' in response.text
        assert 'href="#services-work">Explore Our Services' in response.text
        assert 'href="#free-tools">Explore Free Tools' in response.text
        assert 'src="/media/' not in response.text
        assert (
            '<h2 id="services-title">From clear direction to creative '
            'execution.</h2>'
            in response.text
        )
        assert (
            'Strategy, content, social media, and campaigns — working '
            'together for your brand.'
            in response.text
        )
        assert 'href="#free-tools"' in response.text
        assert 'href="#services-work"' in response.text
        assert 'href="#contact"' in response.text
        for service in (
            'Direction', 'Marketing &amp; Brand Strategy',
            'Creation', 'Content &amp; Visual Production',
            'Presence', 'Social Media Management',
            'Growth', 'Digital Marketing &amp; Campaigns',
        ):
            assert service in response.text
        assert response.text.count('class="service-showcase"') == 4
        assert response.text.count('data-service-phone') == 4
        assert 'Concept demonstration' in response.text
        assert 'class="decorative-layer"' not in response.text
        assert 'hero-composition' not in response.text
        assert 'composition-disc' not in response.text
        assert 'road-sun' not in response.text
        assert 'ritual-vessel' not in response.text
        assert 'One-Page Marketing Plan' in response.text
        assert '30-Day Content Calendar' in response.text
        assert 'Mobile Video Checklist' in response.text
        assert '[Business email placeholder]' in response.text
        assert '[WhatsApp URL placeholder]' in response.text
        assert 'Concept Preview' in response.text
        assert 'Coming soon' in response.text


def test_home_page_rejects_unexpected_input(httpreq):
    with httpreq('/', query={'unexpected': 'value'}):
        assert status == 400


def test_service_phones_preserve_order_and_full_long_descriptions():
    page = fallback_homepage()
    long_description = (
        'An extended service description stays readable and complete. '
        * 10
    )
    page['services'][0]['description'] = long_description
    headline_lines = (page['home']['headline'].splitlines() + ['', ''])[:2]
    headline_emphasis, separator, headline_remainder = (
        headline_lines[1].partition(' ')
    )
    page.update(
        headline_lines=headline_lines,
        headline_emphasis=headline_emphasis,
        headline_remainder=(
            f'{separator}{headline_remainder}' if separator else ''
        ),
        resources_heading_lines=(
            page['home']['resources_heading'].splitlines() + ['', '']
        )[:2],
        about_heading_lines=(
            page['home']['about_heading'].splitlines() + ['', '']
        )[:2],
        contact_heading_lines=(
            page['home']['contact_heading'].splitlines() + ['', '']
        )[:2],
        year=date.today().year,
    )
    page['settings'] = SimpleNamespace(
        env='production', publicurl='https://mahnil.example',
    )
    rendered = TEMPLATE_LOOKUP.get_template('index.mako').render(
        **page, asseturl=lambda path: f'/assets/{path}',
    )

    positions = [
        rendered.index(f'<h3 id="service-label-{service_index}">')
        for service_index in range(4)
    ]
    assert positions == sorted(positions)
    for name in ('Direction', 'Creation', 'Presence', 'Growth'):
        assert f'>{name}</h3>' in rendered
    assert rendered.count('class="service-showcase"') == 4
    assert rendered.count('data-service-phone') == 4
    assert rendered.count('data-service-showcase') == 4
    assert rendered.count('class="service-position-label"') == 4
    assert 'data-service-window' in rendered
    assert rendered.count('id="services-title"') == 1
    assert long_description in rendered
    for screen in ('direction', 'creation', 'presence', 'growth'):
        assert f'/images/service-screen-{screen}.webp' in rendered
    assert 'href="#services-work">Explore Our Services' in rendered
    assert 'href="#free-tools">Explore Free Tools' in rendered


def test_home_page_uses_complete_fallback_during_database_outage(monkeypatch):
    class UnavailableDatabaseSession:
        def __enter__(self):
            raise SQLAlchemyError('simulated database outage')

        def __exit__(self, *args):
            return False

    monkeypatch.setattr(
        pages.app.db, 'session', lambda: UnavailableDatabaseSession(),
    )
    handler = inspect.unwrap(pages.get)
    page = handler(SimpleNamespace())
    fallback = fallback_homepage()
    expected_headline_lines = (
        fallback['home']['headline'].splitlines() + ['', '']
    )[:2]

    assert page['home'] == fallback['home']
    assert page['services'] == fallback['services']
    assert page['projects'] == fallback['projects']
    assert page['tools'] == fallback['tools']
    assert page['headline_lines'] == expected_headline_lines
    assert page['headline_emphasis'] == 'Distinctive'
    assert page['headline_remainder'] == ' content.'
    expected_resources_heading_lines = (
        fallback['home']['resources_heading'].splitlines() + ['', '']
    )[:2]
    assert page['resources_heading_lines'] == expected_resources_heading_lines
    assert page['year'] == date.today().year
