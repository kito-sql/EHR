#!/bin/sh
# Temporary: repeat the concurrency tests N times. Deleted after use.
N=${1:-5}
fails=0
i=1
while [ "$i" -le "$N" ]; do
  start=$(date +%s)
  if timeout 120 python manage.py test scheduling.tests.test_concurrency messaging.tests.test_messaging.ConcurrentDispatchTests --noinput >/tmp/out 2>&1; then
    echo "run $i ok ($(( $(date +%s) - start ))s)"
  else
    fails=$((fails+1)); echo "run $i FAILED"; tail -25 /tmp/out
  fi
  i=$((i+1))
done
echo "failed: $fails of $N"
