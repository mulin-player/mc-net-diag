# 参与开发

## 环境

- Windows 10/11
- Python 3.11+（运行时只用标准库）

```powershell
git clone https://github.com/<you>/mc-net-diag.git
cd mc-net-diag
python -m unittest discover -s tests -v
python app.py
```

## 约定

- 主要逻辑在 `netdiag/`，界面在 `netdiag/static/`；界面故意不依赖前端框架。
- 判定规则集中在 `netdiag/analysis.py`，并配有 `tests/test_analysis.py`。改规则时补测试。
- 不要提交 `data/`、`mc-net-diag-data/`、exe、构建目录或真实测量报告。
- 不要提交带真实 IP / 玩家名 / 节点地址的截图；截图请使用示例数据。
- 新增自动识别来源时，请只读取必要的公开地址与端口信息，不采集账号、令牌或完整日志。

## 提交前

```powershell
python -m unittest discover -s tests -v
```

如修改了界面，请至少手动点一遍：开始诊断 → 生成测试码 → 开始测量 → 标记掉线 → 生成报告 → 导入报告 → 查看建议。
