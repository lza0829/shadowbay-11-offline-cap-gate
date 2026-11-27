"""保证无论从哪个目录调用 pytest，都能 import 到 backend/app。"""

import sys
from pathlib import Path

_BACKEND = Path(__file__).resolve().parent
if str(_BACKEND) not in sys.path:
    sys.path.insert(0, str(_BACKEND))
