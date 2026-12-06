from .electrohold import Electrohold
from .overgas import Overgas
from .sofiyskavoda import SofiyskaVoda

PROVIDERS = {p.id: p for p in (Electrohold(), Overgas(), SofiyskaVoda())}


def get(provider_id):
    return PROVIDERS[provider_id]
