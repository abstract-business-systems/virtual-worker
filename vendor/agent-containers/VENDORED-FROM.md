# Vendored from agent-containers

Wholesale copy of the agent-containers platform (workstation OCI image + `ac`
management CLI + smoke test). Do not patch files here — re-vendor from
upstream to update.

- Upstream: git@github.com:abstract-business-systems/agent-containers.git
- Vendored at commit: 69510e7 (2026-12-11)

To re-vendor:

    cd ~/Workspace/agent-containers && git pull
    rm -rf ../virtual-worker/vendor/agent-containers/bin \
           ../virtual-worker/vendor/agent-containers/image \
           ../virtual-worker/vendor/agent-containers/tests
    cp -r bin image tests ../virtual-worker/vendor/agent-containers/
    # then update the commit hash in this file
