#!/bin/sh
set -e

if [ ! -r /root/.kube/config ]; then
    echo "ERROR: mount a readable kubeconfig for the Kubernetes test cluster"
    exit 1
fi

configuration=$(mktemp)
trap 'rm -f "$configuration"' EXIT
sed 's/127\.0\.0\.1/host.docker.internal/g' /root/.kube/config > "$configuration"
export KUBECONFIG="$configuration"

"$@"
