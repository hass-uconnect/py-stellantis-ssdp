from __future__ import annotations

from urllib.parse import parse_qs, urlsplit

import pytest

from stellantis_ssdp import auth
from stellantis_ssdp.brands import BRANDS, JEEP_EU, Brand


def test_names() -> None:
    assert set(BRANDS) == {
        "JEEP_EU",
        "PEUGEOT_EU",
        "CITROEN_EU",
        "OPEL_EU",
        "VAUXHALL_EU",
        "LANCIA_EU",
    }
    assert all(name == brand.name for name, brand in BRANDS.items())


def test_unique_codes_and_redirects() -> None:
    brands = list(BRANDS.values())
    assert len({b.code for b in brands}) == len(brands)
    assert len({b.oauth_redirect_uri for b in brands}) == len(brands)
    assert len({b.login_page_url for b in brands}) == len(brands)


@pytest.mark.parametrize("brand", list(BRANDS.values()), ids=lambda b: b.name)
def test_login_request(brand: Brand) -> None:
    url = urlsplit(auth.login_request(brand).url)
    q = {k: v[0] for k, v in parse_qs(url.query).items()}

    assert q["brand"] == brand.code
    assert q["redirect_uri"] == f"sp4{brand.code.lower()}://oauth2redirect/"
    assert q["applicationName"] == brand.application_name
    # The login client and credentials are shared
    assert q["client_id"] == JEEP_EU.oauth_client_id
    assert brand.cvs_client_secret == JEEP_EU.cvs_client_secret
    assert brand.ssdp_client_id == JEEP_EU.ssdp_client_id
    assert brand.login_page_url.endswith(".identity.stellantis.com/")
