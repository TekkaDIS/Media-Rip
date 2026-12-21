"""Generate a high-entropy invitation outside the project, never print the password."""
import hashlib
import os
from pathlib import Path
import secrets
import sys

if __name__ == '__main__':
    target = Path(sys.argv[1]).resolve()
    if Path(__file__).resolve().parent in target.parents:
        sys.exit('Choose a new file outside the source tree')
    password = secrets.token_urlsafe(32)
    with os.fdopen(os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'w') as out:
        out.write(password + '\n')
    print(hashlib.sha256(password.encode()).hexdigest())
