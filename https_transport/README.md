# HTTPS ↔ 本机 UDP：单次请求实验

用真实的 TLS 1.3 和 HTTP/1.1，在受控实验环境里完成一次二进制请求和一次回复。客户端核对服务端证书和主机名；服务端只把持有指定客户端证书及其私钥的请求交给本机 UDP 程序。首页如实说明服务用途，不提供隐蔽性保证。

    1 个请求 → HTTPS POST /datagram → 127.0.0.1:固定端口
    1 个回复 ← HTTPS 200            ← 同一 UDP 服务的首个回复

**这不是连续隧道。** 它不接管系统网络，不支持任意目的地址、长会话、多报文回复、HTTP/3、MASQUE 或 FEC。根目录的丢包模拟结果不能当成这里的实测结果。每轮都会新建 TCP/TLS 连接和 UDP 源端口；丢包时 TCP 等待重传，长距离和高丢包线路尤其可能变慢。

## 一条命令验证

在仓库根目录，使用 Python 3.12 与支持 TLS 1.3 的 OpenSSL（含 openssl 命令行），无需安装 Python 依赖：

```sh
python3 -B -m unittest discover -s https_transport -v
```

测试自动生成临时自签证书，启动回环 UDP 回显与 HTTPS 服务，实际调用 `serve` 和 `send`，比对包含零字节的二进制回复。还会测试未授权请求、证书不可信、主机名错误、重复长度、过大包及超时。测试后临时目录清除，不依赖外部网站、账号或网络服务。

## 接入自有测试程序

先运行一个自己控制的 UDP 请求/回复服务，例如监听本机 9000 端口。以下命令在 `https_transport/` 内运行，凭证路径按实际替换。服务端证书的 SAN 应包含实际使用的 IP 或主机名。示例使用单独生成的自签服务端和客户端证书，分别具有 serverAuth、clientAuth 用途。把凭证放在仓库以外，私钥只留在各自机器上。

```sh
# 服务端：只接受单张指定的自签客户端证书，不传客户端私钥
python3 carrier.py serve --udp-port 9000 \
  --cert /secure/server.pem --key /secure/server.key \
  --client-cert /secure/client.pem

# 客户端：从标准输入读到 EOF，原样输出回复；只信任指定服务端证书
printf hello | python3 carrier.py send --host 127.0.0.1 \
  --server-ca /secure/server.pem \
  --cert /secure/client.pem --key /secure/client.key
```

- 默认仅监听 `127.0.0.1:8443`。如需在自有隔离局域网测试，`--bind` 只接受指定的回环或 RFC 1918 IPv4 地址，客户端 `--host` 和服务端证书须匹配。不要对公网开放或做端口转发。
- `GET /` 无需客户端证书；`POST /datagram` 要求指定客户端证书、单个 Content-Length 和 `application/octet-stream`。请求和回复均为 1–1200 字节，不接受分块传输。客户端不能选择 UDP 目标。
- 未提供证书返回 403；不可信证书可能直接在 TLS 握手失败。UDP 端 1 秒内无回复返回 504，端口错误或回复长度非法返回 502。504 不代表上游没有执行请求，因此不自动重试。
- 使用 Python 内置实验 HTTP 服务，最多 16 个并发连接，5 秒套接字操作超时不是绝对总时限。没有生产级防滥用、在线证书吊销、持久会话或自适应抗丢包。TLS 只保护 HTTPS 这一段，不隐藏端点、流量大小和时序。只接入允许该客户端访问的无状态测试服务。
