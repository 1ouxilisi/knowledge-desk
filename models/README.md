# models/

这个目录是给**离线构建**用的。

默认情况下不需要往这里放任何东西：`docker build` 会从 `hf-mirror.com`
下载 `BAAI/bge-small-zh-v1.5`（约 92 MB）写进镜像。

客户机房不能连外网时，把模型目录整个拷进来：

```
models/
└── bge-small-zh-v1.5/
    ├── config.json
    ├── model.safetensors
    ├── tokenizer.json
    ├── tokenizer_config.json
    ├── special_tokens_map.json
    └── vocab.txt
```

再 `docker build -t knowledge-desk:2.0 .`。Dockerfile 检测到
`models/bge-small-zh-v1.5/config.json` 存在就跳过下载，直接把这个目录打进镜像。

模型可以这样拿到（在有网的机器上执行一次）：

```
pip install huggingface_hub
huggingface-cli download BAAI/bge-small-zh-v1.5 --local-dir models/bge-small-zh-v1.5
```

或者从任意一台已经跑起来的 Knowledge Desk 容器里拷：

```
docker cp <容器名>:/opt/models/bge-small-zh-v1.5 ./models/bge-small-zh-v1.5
```
