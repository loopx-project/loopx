import json
import os
import time
from pathlib import Path
import sys
request=json.load(sys.stdin)
oracle=Path(sys.argv[1])
comparison=json.loads(oracle.read_text())
if (oracle.parent/'pause-validator').exists():
    (oracle.parent/'validator-ready').write_text(str(os.getpid()))
    while (oracle.parent/'pause-validator').exists():
        time.sleep(0.03)
observed=json.loads(Path('observation.json').read_text())
if observed!=comparison['expected']:
    raise SystemExit(7)
Path(sys.argv[2]).write_text(json.dumps({'match':True,'turn_key':request.get('turn_key'),
                                        'observed':observed})+'\n')
