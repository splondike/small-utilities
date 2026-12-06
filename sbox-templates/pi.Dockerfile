# This is docker-in-docker
FROM docker.io/library/docker:29

RUN apk add \
    python3 \
    poetry \
    curl \
    fd \
    git \
    ripgrep \
    neovim \
    nodejs \
    npm \
    ""

# Just want to have neovim so I can easily edit coding agent command lines
RUN git clone https://github.com/splondike/dotfiles.git /dotfiles && \
    mkdir -p /root/.config && \
    ln -s /dotfiles/home-public/nvim/dot-config/nvim/ /root/.config/nvim && \
    sed -i '/lazy-plugins/d' '/dotfiles/home-public/nvim/dot-config/nvim/init.lua' && \
    # It does some kind of first boot work that takes a few seconds, frontload that here
    nvim --headless +quit

ENV EDITOR=nvim
# This is what smolmachines uses as the default workdir
WORKDIR /workspace

RUN curl -fsSL https://pi.dev/install.sh | sh && \
    ln -s /root/.pi/agent/bin/pi /usr/local/bin/pi

