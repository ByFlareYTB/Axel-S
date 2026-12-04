"""Point d'entrée : python -m app <commande> (voir app/cli.py)."""
import sys

from .cli import main

sys.exit(main())
