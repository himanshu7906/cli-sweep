import importlib.metadata as metadata
import json
import os
import site
import sys
from pathlib import Path

sys.path = [path for path in sys.path if path]
name, version, location = sys.argv[1:]
dist = metadata.distribution(name)
path = Path(dist.locate_file('')).resolve()
prefix = Path(sys.prefix).resolve()
home = Path.home().resolve()
user = Path(site.getusersitepackages()).resolve()
private = path.is_relative_to(user) or (sys.prefix != sys.base_prefix and path.is_relative_to(prefix))
private = private or (path.is_relative_to(home) and path.is_relative_to(prefix) and os.access(path, os.W_OK))
print(json.dumps(private and path == Path(location).resolve()
                 and dist.version == version
                 and (dist.read_text("INSTALLER") or "").strip() == "pip"
                 and dist.read_text("RECORD") is not None))
