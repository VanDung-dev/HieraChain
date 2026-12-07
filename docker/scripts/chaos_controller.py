#!/usr/bin/env python3
"""
HieraChain Chaos Controller (Socket Edition)
Uses Docker Engine API via unix socket to avoid dependency on docker CLI.
"""

import json
import socket
import argparse
import logging
import http.client

import os
import subprocess

logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')
logger = logging.getLogger("ChaosController")

class K8sClient:
    def __init__(self, namespace: str = "hierachain") -> None:
        self.namespace: str = namespace

    def exec_run(self, pod_name: str, cmd: list[str]) -> str | None:
        """Execute a command in a pod via kubectl exec."""
        # Pod names in K8s are hierachain-node-0, etc.
        # But chaos_controller might receive node1, node2...
        # So we map them if needed.
        target_pod: str = pod_name
        if pod_name.startswith("hierachain-node") and "-" not in pod_name[15:]:
            # Convert hierachain-node1 to hierachain-node-0 (k8s is 0-indexed)
            idx = int(pod_name.replace("hierachain-node", "")) - 1
            target_pod = f"hierachain-node-{idx}"
        
        full_cmd = ["kubectl", "exec", "-n", self.namespace, target_pod, "--"] + cmd
        try:
            result = subprocess.run(full_cmd, capture_output=True, text=True, check=True)
            return result.stdout
        except subprocess.CalledProcessError as e:
            logger.error(f"K8s exec failed on {target_pod}: {e.stderr}")
            return None

class DockerSocketClient:
    def __init__(self, socket_path: str = "/var/run/docker.sock") -> None:
        self.socket_path: str = socket_path

    def post(self, path: str, body: dict[str, object] | None = None) -> tuple[int, str]:
        if not os.path.exists(self.socket_path):
            raise FileNotFoundError(f"Docker socket not found at {self.socket_path}")
        conn = http.client.HTTPConnection("localhost")
        conn.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        conn.sock.connect(self.socket_path)
        
        headers = {"Content-Type": "application/json"}
        conn.request("POST", path, body=json.dumps(body) if body else None, headers=headers)
        res = conn.getresponse()
        data = res.read().decode()
        return res.status, data

    def exec_run(self, container_name: str, cmd: list[str]) -> str | None:
        """Execute a command in a container via Docker API."""
        try:
            # 1. Create exec instance
            status, data = self.post(f"/v1.41/containers/{container_name}/exec", {
                "AttachStdout": True,
                "AttachStderr": True,
                "Cmd": cmd,
                "User": "root"
            })
            
            if status != 201:
                logger.error(f"Failed to create exec on {container_name}: {data}")
                return None
                
            exec_id = json.loads(data)["Id"]
            
            # 2. Start exec instance
            status, data = self.post(f"/v1.41/exec/{exec_id}/start", {"Detach": False, "Tty": False})
            if status != 200:
                logger.error(f"Failed to start exec on {container_name}: {data}")
                return None
                
            return data
        except Exception as e:
            logger.error(f"Docker socket error: {e}")
            return None

class ChaosController:
    def __init__(self) -> None:
        namespace = os.environ.get("K8S_NAMESPACE")
        if namespace:
            logger.info(f"Using Kubernetes Mode (Namespace: {namespace})")
            self.client: DockerSocketClient | K8sClient = K8sClient(namespace)
            self.nodes: list[str] = ["hierachain-node-0", "hierachain-node-1", "hierachain-node-2", "hierachain-node-3"]
        else:
            logger.info("Using Docker Socket Mode")
            self.client = DockerSocketClient()
            self.nodes = ["hierachain-node1", "hierachain-node2", "hierachain-node3", "hierachain-node4"]

    def apply_latency(self, node: str, ms: int = 150, jitter: int = 20, loss: int = 1) -> None:
        logger.info(f"Applying WAN simulation to {node}: {ms}ms latency, {jitter}ms jitter, {loss}% loss")
        
        # Clean up existing rules on wg0 (WireGuard P2P overlay interface)
        self.client.exec_run(node, ["tc", "qdisc", "del", "dev", "wg0", "root"]) 
        
        # Add new latency rule on WireGuard interface
        cmd = ["tc", "qdisc", "add", "dev", "wg0", "root", "netem", 
               "delay", f"{ms}ms", f"{jitter}ms", "distribution", "normal",
               "loss", f"{loss}%"]
        
        if self.client.exec_run(node, cmd) is not None:
            logger.info(f"✅ WAN simulation active on {node}")

    def reset_network(self, node: str) -> None:
        logger.info(f"Resetting network on {node}")
        self.client.exec_run(node, ["tc", "qdisc", "del", "dev", "wg0", "root"])
        logger.info(f"✅ Network reset on {node}")

    def status(self, node: str) -> None:
        print(f"\n--- Network status for {node} ---")
        out = self.client.exec_run(node, ["tc", "qdisc", "show", "dev", "wg0"])
        print(out if out else "No active rules")

def main() -> None:
    parser = argparse.ArgumentParser(description="HieraChain Chaos Controller")
    parser.add_argument("action", choices=["apply", "reset", "status"], help="Action to perform")
    parser.add_argument("--node", help="Specific node (default: all)")
    parser.add_argument("--latency", type=int, default=150, help="Latency in ms (default: 150)")
    parser.add_argument("--jitter", type=int, default=20, help="Jitter in ms (default: 20)")
    parser.add_argument("--loss", type=int, default=1, help="Packet loss percentage (default: 1)")

    args = parser.parse_args()
    controller = ChaosController()
    
    target_nodes = [args.node] if args.node else controller.nodes

    for node in target_nodes:
        if args.action == "apply":
            controller.apply_latency(node, args.latency, args.jitter, args.loss)
        elif args.action == "reset":
            controller.reset_network(node)
        elif args.action == "status":
            controller.status(node)

if __name__ == "__main__":
    main()
