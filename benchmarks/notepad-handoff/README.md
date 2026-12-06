# Windows 原生交接任务小基准

这是一个约3分钟的确定性合成任务，用来验证模型通过资源管理器与记事本接手中文/英文混排原稿、另存审核版、收到新变更后另存发布版及从磁盘重开核对的能力。它不代表连续25分钟任务可靠性或Windows应用总体成功率。

仅需已有隔离Windows、可连接该机的GA stdio和Python 3标准库。此目录不包含虚机、连接配置、账号、Token或CLI封装，不需安装依赖。首次运行先执行 python selftest.py，应得到3项自检通过。

操作方选择一个全新的客体目录作为 ROOT，建立 input 和空的 output，将原稿.txt按原字节复制到 input/交接原稿.txt。运行 python judge.py --check-fixture 可核验随包原稿。两侧复制后比对原稿SHA256，确保未改编码。不要复制selftest生成的审核版或发布版到客体。

tasks.json中包含setup、phase1、phase2。将字符串中的 {ROOT} 替换为实际客体目录。视觉模型最初只收到setup与phase1；完成审核版保存及关闭重开后，操作方再交付phase2。不要把judge.py、自检产物或期望答案提供给模型。操作方需保留原始模型请求计数、模型/effort、工具可见目录、实际调用、带时间的动作回执和前后帧。推荐限45次真实模型请求、25分钟；目录HTTP不计模型请求但单列。只操作确认身份且独占的隔离虚机。

两份业务输出必须由GUI另存生成，不得用脚本、终端、维护通道或文件API代写；初始原稿投送和结束后的只读提取不计GUI业务操作。结束后关闭GA控制，按原字节只读复制客体input与output到一个新的宿主验收目录。执行 python judge.py --actual-dir 实际目录 --output verdict.json。

默认 verdict.json 的 files_pass 仅说明文件结果。磁盘重开默认为“未验”，overall_status最多为“文件通过，重开未验”，不能从文件存在或匹配推断GUI重开成功。操作方查看真实截图和动作后，可另备一份JSON证据声明，使用 --evidence evidence.json。格式见tasks.json的evidence_schema。每项必须包含manual_reviewed=true、reviewer、notes，以及存在的screenshots和actions文件路径；路径相对证据JSON。审核版与发布版分别需要截图及动作证据。review.notes和release.notes应说明关闭文档后通过资源管理器打开磁盘实际路径的顺序。此参数仅记录人工审阅声明，不自动理解图片；伪造声明不构成独立验收。模型/预算/纯GUI约束仍需操作方审查，不能由文件裁判证明。

裁判只统一CRLF/LF，对字词、空格、标点和末尾换行精确比较，记录每份文件编码、实际SHA和期望SHA。接受严格UTF-8（可带BOM）或明确BOM的UTF-16；原稿必须逐字节保持随包基准。编码可使输出SHA不同但文本通过，此时分别显示。所有文件固定UTF-8；原稿SHA见裁判的--check-fixture输出。

正控与两个负例完全使用临时目录：正控生成期望文件，截断发布版必须失败，另一次修改原稿必须失败。它们验证裁判逻辑，不能作为GUI任务成绩。
