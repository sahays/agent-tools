from gemini_usage.config import DEFAULT_REGIONS, resolve_config


def test_flag_overrides_env():
    env = {"GEMINI_USAGE_PROJECT": "env-proj", "GEMINI_USAGE_MODELS": "env-model"}
    cfg = resolve_config(project="flag-proj", models="flag-model", env=env)
    assert cfg.project == "flag-proj"
    assert cfg.models == ["flag-model"]


def test_env_used_when_no_flag():
    env = {
        "GEMINI_USAGE_PROJECT": "env-proj",
        "GEMINI_USAGE_MODELS": "a, b ,c",
        "GEMINI_USAGE_REGIONS": "us-central1",
    }
    cfg = resolve_config(env=env)
    assert cfg.project == "env-proj"
    assert cfg.models == ["a", "b", "c"]
    assert cfg.regions == ["us-central1"]


def test_project_falls_back_to_google_cloud_project():
    env = {"GOOGLE_CLOUD_PROJECT": "gcp-proj"}
    cfg = resolve_config(env=env)
    assert cfg.project == "gcp-proj"


def test_regions_default_when_unset():
    cfg = resolve_config(env={})
    assert cfg.regions == list(DEFAULT_REGIONS)
    assert cfg.models == []  # no default models


def test_sa_key_precedence():
    env = {"GOOGLE_APPLICATION_CREDENTIALS": "/adc/key.json"}
    # Flag wins.
    assert resolve_config(sa_key_file="/flag/key.json", env=env).sa_key_file == "/flag/key.json"
    # Env used when no flag.
    assert resolve_config(env=env).sa_key_file == "/adc/key.json"
    # GEMINI_USAGE_SA_KEY wins over GOOGLE_APPLICATION_CREDENTIALS.
    env2 = {
        "GEMINI_USAGE_SA_KEY": "/sa/key.json",
        "GOOGLE_APPLICATION_CREDENTIALS": "/adc/key.json",
    }
    assert resolve_config(env=env2).sa_key_file == "/sa/key.json"


def test_use_vm_sa_flag_and_env():
    # Flag wins.
    assert resolve_config(use_vm_sa=True, env={}).use_vm_sa is True
    # Env truthy values.
    assert resolve_config(env={"GEMINI_USAGE_USE_VM_SA": "true"}).use_vm_sa is True
    assert resolve_config(env={"GEMINI_USAGE_USE_VM_SA": "0"}).use_vm_sa is False
    assert resolve_config(env={}).use_vm_sa is False


def test_numeric_coercion():
    env = {"GEMINI_USAGE_MAX_CONCURRENCY": "32", "GEMINI_USAGE_TIMEOUT": "12.5"}
    cfg = resolve_config(env=env)
    assert cfg.max_concurrency == 32
    assert cfg.timeout == 12.5
    # Flag overrides env.
    assert resolve_config(max_concurrency=8, env=env).max_concurrency == 8
