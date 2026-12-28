# Run it on Kubernetes

[deploy/k8s/policybound.yaml](../deploy/k8s/policybound.yaml) is a Deployment, a volume for the database and a
Service. CI applies it to a [kind](https://kind.sigs.k8s.io/) cluster on every push and runs
[smoke.sh](../deploy/k8s/smoke.sh): the app answers, the staff side is locked, and after the pod is deleted its
replacement still has the data. It has not been run on a paid cluster.

```bash
kind create cluster
docker build -t policybound:latest . && kind load docker-image policybound:latest
kubectl create secret generic policybound --from-env-file=deploy/.env   # the keys; never commit them
kubectl apply -f deploy/k8s/policybound.yaml
deploy/k8s/smoke.sh
kubectl port-forward svc/policybound 8080:80                            # http://localhost:8080
```

- **One pod.** SQLite allows one writer and open chats live in the server's memory, so the old pod stops before the new
  one starts: an update means a few seconds of downtime. More pods need the store in PostgreSQL first.
- **Locked down.** The container runs as a normal user with a read-only file system, no Linux capabilities and no
  cluster credentials.
- **Probes.** Kubernetes sends traffic once the app answers, and restarts it if it stops answering.
- **On the internet** it needs an Ingress with HTTPS in front, which depends on the cluster, so none is included.
