# pyright: reportMissingTypeStubs=false, reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false
# boto3 ships without type information.
"""Secrets from AWS SSM Parameter Store into the environment, once, at Lambda startup.

``SSM_PARAMETERS="DATABASE_URL=/vrag/database_url,ANTHROPIC_API_KEY=/vrag/anthropic_api_key"``.
SecureString values are decrypted by SSM; they never appear in Terraform state, the image or
the Lambda configuration (ADR-7: Parameter Store, not Secrets Manager).
"""

import os


def parse_spec(spec: str) -> dict[str, str]:
    """``"A=/x,B=/y"`` -> ``{"/x": "A", "/y": "B"}`` (parameter name -> environment variable)."""
    out: dict[str, str] = {}
    for item in spec.split(","):
        item = item.strip()
        if not item:
            continue
        env, sep, name = item.partition("=")
        if not sep or not env.strip() or not name.strip().startswith("/"):
            raise ValueError(f"SSM_PARAMETERS entries look like ENV=/param/name, got {item!r}")
        out[name.strip()] = env.strip()
    return out


def load_ssm_parameters(spec: str) -> list[str]:
    """Set the environment variables named in ``spec``. Returns the variables set."""
    wanted = parse_spec(spec)
    if not wanted:
        return []
    import boto3

    response = boto3.client("ssm").get_parameters(Names=list(wanted), WithDecryption=True)
    if response.get("InvalidParameters"):
        raise RuntimeError(f"missing SSM parameters: {response['InvalidParameters']}")
    for p in response["Parameters"]:
        os.environ[wanted[p["Name"]]] = p["Value"]
    return sorted(wanted.values())
