"""Brand configurations.

The values come from the official "SPACE" (2.0) Android apps (Jeep 2.0
``com.stellantis.mobile.app.space.jeep.emea`` 02.11.26100600), file
``assets/raw-fr-rFR/prod_<brand>_parameters.json`` and the login code. The
other brands of the SPACE apps (MyPeugeot 2.0, MyCitroën 2.0, MyOpel 2.0,
MyVauxhall 2.0, MyLancia) share the login client and the credentials. See
docs/API.md.
"""

from __future__ import annotations

from dataclasses import dataclass, replace

# Identity provider (ForgeRock AM) shared by the Stellantis-branded apps. The
# login itself happens on the Central Login Page (identity.stellantis.com),
# a Gigya global site that covers all the Stellantis brands.
IDP_URL = "https://idpcvs.stellantis.com"
REALM = "clientsB2CStellantis"
CLP_API_KEY = "4_RW75yLP747IEThatXNdPhg"
# Gigya global site behind the Central Login Page
CLP_GIGYA_URL = "https://loginglobal.stellantis.com"

# Gateway of the SSDP vehicle API (IBM API Connect)
SSDP_URL_EU = (
    "https://apic-token-eu.ssdp.stellantis.com/iov-prod/extra/apim-customer/apim-b2c/v1"
)

# The ex-PSA API, used for the SMS enrollment and the remote-command token
PSA_API_URL = "https://api.groupe-psa.com"

# inWebo soft-token service
INWEBO_URL = "https://otp.mpsa.com"
INWEBO_MAC_ID = "bb8e981582b0f31353108fb020bead1c"


@dataclass(frozen=True)
class Brand:
    """Configuration of a brand app"""

    name: str
    # Brand code sent to the login page
    code: str
    # Application name sent to the login page
    application_name: str
    # ForgeRock AM base URL and realm
    idp_url: str
    realm: str
    # OAuth client of the login (CLP). The token endpoint authenticates it
    # with the CVS secret.
    oauth_client_id: str
    oauth_redirect_uri: str
    # Gigya site of the login page, its URL and the brand's login page (used as
    # the origin of the Gigya requests)
    login_api_key: str
    login_url: str
    login_page_url: str
    # CVS client, used for the ex-PSA API
    cvs_client_id: str
    cvs_client_secret: str
    # SSDP gateway and its IBM API Connect client
    ssdp_url: str
    ssdp_client_id: str
    ssdp_client_secret: str
    psa_api_url: str
    inwebo_url: str
    inwebo_mac_id: str
    # Default locale (language-COUNTRY)
    locale: str

    def __str__(self) -> str:
        return self.name


JEEP_EU = Brand(
    name="JEEP_EU",
    code="JE",
    application_name="myJeep",
    idp_url=IDP_URL,
    realm=REALM,
    oauth_client_id="0fb84b09-0201-445c-a2f3-25b03cf02aa5",
    oauth_redirect_uri="sp4je://oauth2redirect/",
    login_api_key=CLP_API_KEY,
    login_url=CLP_GIGYA_URL,
    login_page_url="https://jeep.identity.stellantis.com/",
    cvs_client_id="ab36a484da426b123aaa0dafb1a25a6a",
    cvs_client_secret="92e511c89b4aa1e33ff22f9c5f1e676c",
    ssdp_url=SSDP_URL_EU,
    ssdp_client_id="7f6ba14360bbbfc4eea9dcd1765c28fc",
    ssdp_client_secret="e09363689c8ea6447c4bd45c7ae5e7ab",
    psa_api_url=PSA_API_URL,
    inwebo_url=INWEBO_URL,
    inwebo_mac_id=INWEBO_MAC_ID,
    locale="en-GB",
)


def _space_brand(name: str, code: str, app: str, site: str) -> Brand:
    """A brand of another "SPACE" (2.0) app.

    All the SPACE apps share the login client and the API credentials (the
    login client accepts the redirect URI of each brand code). They differ in
    the brand code (``brand`` login parameter and ``sp4<code>`` redirect
    scheme), the login page and the application name. Only Jeep has been
    tested with a real account.
    """

    return replace(
        JEEP_EU,
        name=name,
        code=code,
        application_name=app,
        oauth_redirect_uri=f"sp4{code.lower()}://oauth2redirect/",
        login_page_url=f"https://{site}.identity.stellantis.com/",
    )


PEUGEOT_EU = _space_brand("PEUGEOT_EU", "AP", "myPeugeot", "peugeot")
CITROEN_EU = _space_brand("CITROEN_EU", "AC", "myCitroen", "citroen")
OPEL_EU = _space_brand("OPEL_EU", "OP", "myOpel", "opel")
VAUXHALL_EU = _space_brand("VAUXHALL_EU", "VX", "myVauxhall", "vauxhall")
LANCIA_EU = _space_brand("LANCIA_EU", "LA", "myLancia", "lancia")

BRANDS: dict[str, Brand] = {
    b.name: b
    for b in (JEEP_EU, PEUGEOT_EU, CITROEN_EU, OPEL_EU, VAUXHALL_EU, LANCIA_EU)
}
