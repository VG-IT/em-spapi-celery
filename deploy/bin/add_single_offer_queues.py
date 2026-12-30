# -*- coding: utf-8 -*-
"""Append missing SpapiSingleItemOfferUpdate_{MP} queues to CELERY_OFFER_QUEUES.

The single-ASIN offer task has its own queue per marketplace. A host whose offer
worker does not list it leaves those tasks in Redis forever, with no error. This
script derives the marketplaces from the existing SpapiItemOffersUpdate_{MP}
entries and appends only what is missing, so it is safe to run repeatedly.

It is meant to be streamed over ssh stdin rather than pasted into a quoted
remote command, because a local double-quoted string would mangle its quotes:

  ssh host 'sudo -n python3 - '         < deploy/bin/add_single_offer_queues.py
  ssh host 'sudo -n python3 - --apply'  < deploy/bin/add_single_offer_queues.py

Without --apply it only prints OLD/NEW/ADD. It refuses to guess when the file
has zero or several CELERY_OFFER_QUEUES lines (zero usually means the legacy
CELERY_QUEUES form, where adding a specific variable would change what the
worker subscribes to) or a quoted value. The replacement keeps the original
owner, group and mode: run-worker.sh sources this file as Admin, so a file
that silently became root-only would crash-loop the worker.
"""

import os
import re
import sys
import tempfile

DEFAULT_PATH = '/etc/conf.d/em_celery'
OFFER = 'SpapiItemOffersUpdate_'
SINGLE = 'SpapiSingleItemOfferUpdate_'


def main(argv):
  apply = '--apply' in argv
  path = DEFAULT_PATH
  if '--file' in argv:
    path = argv[argv.index('--file') + 1]

  with open(path) as f:
    lines = f.read().splitlines(keepends=True)

  idx = [i for i, l in enumerate(lines) if re.match(r'\s*CELERY_OFFER_QUEUES=', l)]
  if len(idx) != 1:
    sys.exit('ABORT: %d CELERY_OFFER_QUEUES lines (legacy CELERY_QUEUES?)' % len(idx))
  raw = lines[idx[0]].split('=', 1)[1].strip()
  if raw[:1] in ('"', "'"):
    sys.exit('ABORT: quoted CELERY_OFFER_QUEUES value, handle manually')

  qs = [q.strip() for q in raw.split(',') if q.strip()]
  base = [q.split(':')[0] for q in qs]
  mps = [b[len(OFFER):] for b in base if b.startswith(OFFER)]
  add = []
  for m in mps:
    q = SINGLE + m
    if q not in base and q not in add:
      add.append(q)
  new = qs + add
  if len(set(q.split(':')[0] for q in new)) != len(new):
    sys.exit('ABORT: duplicate queues in result')

  print('OLD', ','.join(qs))
  print('NEW', ','.join(new))
  print('ADD', ','.join(add) or '-')
  if not apply or not add:
    return

  lines[idx[0]] = 'CELERY_OFFER_QUEUES=' + ','.join(new) + '\n'
  st = os.stat(path)
  fd, tmp = tempfile.mkstemp(dir=os.path.dirname(os.path.abspath(path)), prefix='.em_celery.')
  try:
    with os.fdopen(fd, 'w') as f:
      f.writelines(lines)
    os.chown(tmp, st.st_uid, st.st_gid)
    os.chmod(tmp, st.st_mode & 0o7777)
    os.replace(tmp, path)
  except Exception:
    os.unlink(tmp)
    raise
  print('WRITTEN', path)


if __name__ == '__main__':
  main(sys.argv[1:])
