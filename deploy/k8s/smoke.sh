#!/usr/bin/env bash
# Is it up, is the staff side locked, and does the data outlive the pod? Runs against the current kubectl context.
set -euo pipefail
kubectl rollout status deploy/policybound --timeout=90s
kubectl port-forward svc/policybound 8080:80 >/dev/null & forward=$!
trap 'kill $forward 2>/dev/null || true' EXIT
for _ in $(seq 20); do curl -fs localhost:8080/api/business >/dev/null && break; sleep 0.5; done
curl -fs localhost:8080/api/business | grep -q Kitebird
test "$(curl -s -o /dev/null -w '%{http_code}' localhost:8080/metrics)" = 401

kubectl exec deploy/policybound -- python -c "
from policybound.store import Store
Store('/data/store.db').audit(actor='smoke', action='before-restart', args={}, outcome='ok', detail='written')"
old=$(kubectl get pod -l app=policybound -o name)
kubectl delete "$old" --wait
kubectl rollout status deploy/policybound --timeout=90s
test "$(kubectl get pod -l app=policybound -o name)" != "$old"
kubectl exec deploy/policybound -- policybound audit --limit 5 | grep -q before-restart
echo "up, locked, and the data survived a new pod"
