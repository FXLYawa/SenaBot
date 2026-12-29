# Python 持续集成

[Python CI](../.github/workflows/pytest.yml) 在 PR 创建、重新打开和更新时运行，也检查推送到 `develop` 和 `main` 的提交。PR 使用 GitHub 生成的合并候选版本，覆盖仓库中 pytest 默认发现的全套测试。工作流只需要读仓库的权限，无需模型密钥。

检查名为 `pytest`，可在分支保护规则中选为必需检查。工作流本身不修改仓库规则。运行环境为 Windows x64、Python 3.12，超时上限为 15 分钟。测试中的桌面连接使用本机回环地址，模型使用测试替身。

## 在本地复现

在仓库根目录用 PowerShell 创建独立环境。已有 Python 3.12 虚拟环境时可跳过第一行。

```powershell
py -3.12 -m venv .venv
$env:PYTHONUTF8 = "1"
$env:NO_PROXY = "localhost,127.0.0.1"
.\.venv\Scripts\python.exe -m pip install -r requirements.txt -r requirements-test.txt
.\.venv\Scripts\python.exe -m pytest -ra --tb=short --junitxml=output/ci/pytest.xml --alluredir=output/ci/allure-results --clean-alluredir
```

每次会清空上述 Allure 结果目录。普通本地回归可直接用 `.\.venv\Scripts\python.exe -m pytest -q`。

## 定位失败

1. 在 PR 的 Checks 中打开 `pytest`，查看 `Run the full pytest suite` 的失败摘要。节点名包含测试文件、类、函数和参数化用例 ID。复制节点名并加引号即可单独重跑，例如 `.\.venv\Scripts\python.exe -m pytest -vv "tests/core/agent/test_flows.py::RunFlowTests::test_run_dispatches_queries_and_routes_out_of_order_results_by_key"`。
2. 在 Actions 运行页下载 `pytest-results`，保留 14 天。解压后，`pytest.xml` 是 JUnit 报告，`allure-results/` 是 Allure 原始结果。装有 [Allure CLI](https://allurereport.org/docs/pytest/) 时，在解压目录执行 `allure serve allure-results` 查看交互报告。JUnit 可能单独计入子测试，汇总数与 pytest 收集的主测试数可能不同。
3. pytest 失败会使检查失败，后续步骤仍会尝试上传报告。依赖安装失败或任务被取消时可能没有报告，请先检查对应步骤的日志。

## 验证工作流改动

在测试分支的 PR 上先运行正常回归，再用一个带参数 ID 的临时失败用例验证检查变红、日志可定位、报告可下载。提交恢复后确认检查重新通过，并检查最终差异中没有临时用例。不要在共享目标分支上注入故障。
