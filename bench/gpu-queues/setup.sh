set -x
sudo apt-get update -qq; sudo apt-get install -yqq task-spooler tmux > /dev/null
D=$PWD/bench/gpu-queues
for u in ana ben; do sudo useradd -m -s /bin/bash $u; done
[ -f ~/.ssh/id_ed25519 ] || ssh-keygen -qt ed25519 -N '' -f ~/.ssh/id_ed25519
for u in ana ben; do sudo install -d -o $u -m 700 /home/$u/.ssh; sudo install -o $u -m 600 ~/.ssh/id_ed25519.pub /home/$u/.ssh/authorized_keys; done
sudo systemctl start ssh; sudo mkdir -p /srv/t/cards; sudo chmod -R 777 /srv/t; grep XDG /etc/environment; sudo sed -i '/^XDG/d' /etc/environment
sudo install -m 755 $D/nvidia-smi /usr/local/bin/nvidia-smi
P=https://github.com/Nukesor/pueue/releases/download/v4.0.5
for b in pueue pueued; do sudo curl -fsSL -o /usr/local/bin/$b $P/$b-x86_64-unknown-linux-musl; sudo chmod 755 /usr/local/bin/$b; done
git clone -q https://github.com/justanhduc/task-spooler /tmp/gts; git -C /tmp/gts log -1 --format=%H
(cd /tmp/gts; mkdir -p cuda/include cuda/lib64; cp $D/nvml.h cuda/include/; for l in nvidia-ml cudart cublas; do gcc -shared -fPIC -I$D -o cuda/lib64/lib$l.so $D/nvml.c; done
 make CUDA_HOME=$PWD/cuda all 2>&1 | tail -5; sudo cp cuda/lib64/*.so /usr/local/lib/; sudo ldconfig; sudo install -m 755 ts /usr/local/bin/gts-real; printf '#!/bin/sh\nTS_SOCKET=/tmp/gts-$(id -u) exec gts-real "$@"\n' | sudo tee /usr/local/bin/gts; sudo chmod 755 /usr/local/bin/gts)
for u in ana ben; do for f in train.py lib.sh result.py; do sudo install -o $u -m 644 $D/$f /home/$u/$f; done; sudo install -d -o $u /home/$u/bin; sudo install -o $u -m 755 $D/gpu /home/$u/bin/gpu
 for f in $D/s-*.sh; do sudo install -o $u -m 755 $f /home/$u/; done; done
sudo rm -rf /opt/lc; sudo python3 -m venv /opt/lc; sudo /opt/lc/bin/pip install -q $PWD simple-gpu-scheduler; sudo ln -s /opt/lc/bin/loadcap /opt/lc/bin/simple_gpu_scheduler /usr/local/bin/
printf 'Host *\n StrictHostKeyChecking no\n LogLevel ERROR\n' > ~/.ssh/config
systemctl --version | head -1; loginctl show-logind 2>/dev/null | grep -i kill; tsp -V; gts -V; pueue --version; loadcap --version; nvidia-smi; nproc; free -g | head -2
