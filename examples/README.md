# 合成演练

在包根运行以下命令。脚本将八份文本复制到临时目录，使用演练计划与人工换锚记录，执行签发、回滚校验及独立复算，最后清理目录。

~~~sh
python3 -B examples/run_minimal_demo.py
python3 -B examples/run_minimal_demo.py --stdlib-only
~~~

两次均应打印 partial 和同一摘要指纹。样例中的数据库名称、号码、日期、化学描述和许可均为构造数据，不代表实际登记或真实文献。sample_outputs 只示意部分字段。需保留输出时按根目录 README 执行。正式案例须重新制定计划和证据链。
