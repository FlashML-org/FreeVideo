# Linux

[English](Linux.md) · 中文

FreeVideo 支持 x86_64 Linux，需要 NVIDIA 显卡和 580 及以上版本的驱动，目前不能使用 AMD 和 Intel 显卡。桌面环境下，AppImage 的用法与 Windows 启动器相同；在终端或服务器上，运行 `./setup.sh` 会一次装好，之后用 `freevideo` 命令打开。

## 桌面：AppImage

1. [下载 FreeVideo-Linux-x86_64.AppImage](https://github.com/FlashML-org/FreeVideo/releases/latest/download/FreeVideo-Linux-x86_64.AppImage)。
2. 在文件属性中勾选**允许作为程序执行**，或运行 `chmod +x FreeVideo-Linux-x86_64.AppImage`，然后打开它。
3. 保持**自动安装**，选择安装的文件夹，点击**安装**。FreeVideo 会在浏览器中打开，模型在首次需要时下载。要使用以前下载过的模型，安装完成后在启动器里点**模型 → 使用已有模型文件夹**，添加它们所在的文件夹。

安装完成后，应用菜单和桌面上会出现 FreeVideo，启动器也会像 Windows 版一样自动更新。AppImage 需要 2022 年以后的发行版（Ubuntu 22.04、Debian 12、Fedora 36、RHEL 9 或更新版本）；更老的系统请使用下面的终端安装方式。如果系统缺少 Git 或 C++ 编译器，FreeVideo 会在安装时自行下载，不需要管理员权限。

## 终端：一条命令

```bash
git clone https://github.com/FlashML-org/FreeVideo.git && cd FreeVideo
./setup.sh
```

安装程序会检查显卡、内存和硬盘，显示安装计划，确认后安装运行环境和模型，然后启动 FreeVideo 服务，并在浏览器中打开 FreeVideo。所有文件都在 FreeVideo 文件夹内。

之后在任意终端输入 `freevideo` 即可再次打开。FreeVideo 服务会在后台持续运行，直到手动停止：

| 命令 | 作用 |
| --- | --- |
| `freevideo` | 打开 FreeVideo；服务没有运行时先启动它 |
| `freevideo status` | 查看是否在运行，以及访问地址 |
| `freevideo stop` | 停止 FreeVideo 服务；有视频正在生成时需加 `--force` |
| `freevideo restart` | 重启 FreeVideo 服务；正在生成的视频会停止 |

执行 `git pull` 后，再运行 `freevideo` 会重启服务加载新版本；如果有视频正在生成，则保持运行，并提示稍后重启。服务默认使用 8188 端口，被其他程序占用时自动改用下一个空闲端口；也可以用 `freevideo open --port 8190` 指定端口。

## 服务器：从其他电脑使用

在没有桌面的服务器上，安装结束时会打印访问地址和一条 SSH 命令。FreeVideo 只接受服务器本机的连接，其他电脑通过 SSH 隧道访问。在自己的电脑上运行：

```bash
ssh -N -L 8188:127.0.0.1:8188 用户名@服务器
```

然后在浏览器中打开 http://127.0.0.1:8188/?freevideo=launch 。

如果希望局域网内的电脑不经过 SSH 直接访问：

```bash
freevideo server --listen 0.0.0.0
```

这会打印一个带访问令牌的链接和对应的二维码（可用手机相机扫描），持有链接的人都可以使用这台服务器上的 FreeVideo；用 `freevideo server --listen 0.0.0.0 --new-token` 可以换一个新链接，`freevideo status` 可以再次查看。服务本身仍然只监听服务器本机，前面的访问代理会拒绝所有不带令牌的请求。连接没有加密，请只在可信的网络中使用，或加上 `--tls-cert cert.pem --tls-key key.pem` 使用 HTTPS。通过链接只能打开安装目录输入文件夹中 FreeVideo 自己子文件夹里的图片。

如果路由器、容器或 VPN 给服务器换了一个地址或端口，请先用那个地址打开一次链接，再允许它：在服务器上的 FreeVideo 里点顶栏的“手机连接”，再点“允许”；没有屏幕时运行 `freevideo allow-address 10.20.30.40:8190`。只能允许数字写的内网地址。`freevideo allow-address` 会列出已允许的地址，加 `--remove` 可以移除。经同一个地址进来的设备算作一台：其中一台多次输错密码，其他设备也要一起等。

其他电脑上的脚本和 AI 助手可以通过一套单独的小接口生成图片和视频，默认关闭：运行 `freevideo programs on` 后会显示地址、连接密钥和一个例子。拿到密钥的程序可以传文件、生成图片和视频、取回自己的结果，看不到已有的作品，也不能改设置。`freevideo programs` 再次显示密钥，`freevideo programs replace` 更换密钥，`freevideo programs off` 关闭。修改访问密码或更换访问链接后，原来的密钥也会失效。

如需随服务器启动，加上 `--enable`，FreeVideo 会注册为 systemd 用户服务；若要在注销后保持运行、开机自动启动，还需运行一次 `sudo loginctl enable-linger $USER`。`freevideo server --disable` 会移除这个服务。

## 命令行生成

引擎也可以不经过页面直接运行：

```bash
./freevideo generate --prompt-file prompt.txt --out video.mp4
./test.sh
```

`./freevideo --help` 列出全部命令。

## 常见问题

- **AppImage 打不开**：部分系统缺少 FUSE。可以加上 `--appimage-extract-and-run` 运行，或安装 `fuse3`。
- **FreeVideo 没有启动**：运行 `freevideo status` 查看上次的错误。日志在安装目录的 `launcher` 文件夹中（`service.log`，服务自身的输出在 `comfy-runs`）。
- **端口被占用**：有其他程序在使用该端口，可以用 `freevideo open --port 8190` 换一个端口。
