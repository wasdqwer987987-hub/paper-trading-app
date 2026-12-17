变更单：安装 Docker，并把模拟交易网站放进容器

- 目的：让网站在 container（容器）里运行。
- 范围：只使用 paper trading（模拟交易），地址是 https://paper-api.alpaca.markets。
- 计划改动：在服务器安装 Docker；把 GitHub 上的 Dockerfile 和 .dockerignore 放到服务器；构建网站镜像（image）；启动网站容器。
- 访问方式：容器里的网站监听 0.0.0.0，但只映射到服务器本机的 127.0.0.1:8080。Mac 仍然通过 SSH 隧道打开页面。
- 数据：把现有的 /home/ubuntu/paper-trading-app/trading.db 挂载到容器里的 /data/trading.db，保留用户 wenning、登录记录和版本记录。数据库不放进 GitHub。
- 切换：先确认容器能启动，再停掉现在用 nohup 运行的网站，避免两个程序同时占用 8080 端口。
- 不改：不换服务器；不启动两个策略的 --trade；不删除 trading.db。
- 回退：停掉网站容器，再用原来的方式启动 python3 app.py。
- 风险：2026-12-16 查看时，服务器内存大约 909Mi，没有 Swap（内存不够时用的磁盘缓冲）。Docker 和容器会多占一些内存。如果不够，先停下来告诉你。
- 记录：容器配置这一版是 GitHub 上的 fda470d。服务器真正换成容器版本后，再在服务器上另写一份版本更新记录。
