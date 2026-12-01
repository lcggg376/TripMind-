# 旅行规划评测

在已初始化 Git 并创建首次提交的项目根目录运行。离线回归从固定用例和参考资料验证别名匹配、硬性约束和评分规则。

~~~bash
python -m pytest tests/travel_benchmark -q
~~~

联机冒烟使用项目的模型与高德配置，会实际消耗配额。每次新实验指定单独的输出目录。

~~~bash
python -m tests.travel_benchmark run --smoke --out artifacts/travel-benchmark/smoke
python -m tests.travel_benchmark replay --out artifacts/travel-benchmark/smoke
python -m tests.travel_benchmark report --out artifacts/travel-benchmark/smoke
~~~

上海、南京用例以及盲评规则分别位于 data/ 和 RUBRIC.md。用例采用冻结日期。四城比较实验见 [四城评测](README_FOUR_CITY.md)。
