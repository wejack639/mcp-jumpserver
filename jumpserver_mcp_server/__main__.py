import sys

from pydantic import ValidationError

from .config import Settings
from .server import create_server


def main() -> None:
    try:
        settings = Settings()
    except ValidationError as exc:
        fields = sorted({str(error["loc"][0]).upper() for error in exc.errors()})
        print(
            "[mcp-jumpserver] Missing or invalid configuration: "
            f"{', '.join(fields)}. See .env.example.",
            file=sys.stderr,
        )
        raise SystemExit(2) from None
    create_server(settings).run(transport="stdio")


if __name__ == "__main__":
    main()
