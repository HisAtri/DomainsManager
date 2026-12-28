from functools import lru_cache

from domainsmanager_lookup._internal.whois_profiles.builtin import (
    create_ac_profile,
    create_ae_profile,
    create_at_profile,
    create_au_profile,
    create_be_profile,
    create_br_profile,
    create_ca_profile,
    create_cc_profile,
    create_cl_profile,
    create_cn_profile,
    create_co_profile,
    create_de_profile,
    create_dk_profile,
    create_do_profile,
    create_edu_profile,
    create_ee_profile,
    create_eu_profile,
    create_fr_profile,
    create_gg_profile,
    create_hk_profile,
    create_hu_profile,
    create_ie_profile,
    create_il_profile,
    create_im_profile,
    create_in_profile,
    create_io_profile,
    create_it_profile,
    create_je_profile,
    create_jp_profile,
    create_me_profile,
    create_mx_profile,
    create_my_profile,
    create_nl_profile,
    create_nu_profile,
    create_nz_profile,
    create_pl_profile,
    create_ru_profile,
    create_sa_profile,
    create_se_profile,
    create_sh_profile,
    create_sk_profile,
    create_tr_profile,
    create_tw_profile,
    create_us_profile,
    create_ws_profile,
)
from domainsmanager_lookup._internal.whois_profiles.builtin.regional import (
    create_regional_profiles,
)
from domainsmanager_lookup._internal.whois_profiles.registry import WhoisProfileRegistry


def build_default_whois_registry() -> WhoisProfileRegistry:
    registry = WhoisProfileRegistry()
    for factory in (
        create_cn_profile,
        create_de_profile,
        create_br_profile,
        create_nl_profile,
        create_au_profile,
        create_in_profile,
        create_ru_profile,
        create_pl_profile,
        create_it_profile,
        create_us_profile,
        create_co_profile,
        create_cc_profile,
        create_ca_profile,
        create_do_profile,
        create_eu_profile,
        create_fr_profile,
        create_hk_profile,
        create_io_profile,
        create_tw_profile,
        create_sh_profile,
        create_jp_profile,
        create_me_profile,
        create_se_profile,
        create_be_profile,
        create_at_profile,
        create_dk_profile,
        create_mx_profile,
        create_nz_profile,
        create_cl_profile,
        create_tr_profile,
        create_ie_profile,
        create_hu_profile,
        create_sk_profile,
        create_my_profile,
        create_il_profile,
        create_ae_profile,
        create_sa_profile,
        create_ee_profile,
        create_edu_profile,
        create_gg_profile,
        create_ac_profile,
        create_im_profile,
        create_je_profile,
        create_nu_profile,
        create_ws_profile,
    ):
        registry.register(factory())
    for profile in create_regional_profiles():
        registry.register(profile)
    return registry


@lru_cache(maxsize=1)
def get_default_whois_registry() -> WhoisProfileRegistry:
    return build_default_whois_registry()
