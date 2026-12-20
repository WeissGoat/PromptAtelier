# 背景库的日常使用与发布

仍从原来的组名和成员目录选择背景。首次迁移保留 60 个组、773 个入口，指向 289 份源。原根目录的 tags.txt 只保存在首轮备份和旧提交中。not_tags_dir_images.txt 保留。

## 选择和编辑

- 例如 environment/1745600896 和 enviroment_select/1745600896 - 快捷方式 指向同一份 bg_0263。任务继续使用旧路径，同名或同源的不同入口可以单独选择。
- 随机池 NodePoolSpec 和批处理 SelectorSpec 默认按入口计数。需要按源等概率选取时，在对应配置中加 unique_backgrounds: true。随机池先应用勾选，再按源 ID 去重。
- Web 源文件面板中，多个入口共用时默认选择「仅此位置」。保存后分配新 ID，集合中的路径不变。「修改共享背景」会列出受影响的入口。直接用资源管理器编辑入口内的 tags.txt 会修改所有引用。
- 节点在 nodes/bg_编号__原名/。编号分配后保持不变。集合在 collections/bgset_编号.yaml，folder 是原组名，members 的 name 是成员目录名，ref 是源编号。新加引用时复用编号。未被引用的源会列在 unused，工具不会删除源。

## 直接管理集合

在 refactor 目录运行下列命令。查看命令只列出集合和引用，不显示素材正文。新增、移动、重命名和移除默认只预览，确认路径和引用数后，在同一条命令末尾加 `--apply` 才会写入。下方使用示例组名，首次向新组添加成员时会自动建立集合。

~~~sh
# 查看全部集合、某一组成员、某一源的引用
uv run python ../design/背景/tools/views.py list
uv run python ../design/背景/tools/views.py list --group environment
uv run python ../design/背景/tools/views.py list --ref bg_0263

# 复用已有背景
uv run python ../design/背景/tools/views.py add --ref bg_0263 --dest "示例组/海边"

# 从一个本地文本文件新增独立背景，原文件保留，工具按原字节复制并分配编号
uv run python ../design/背景/tools/views.py add --tags-file "./tags.txt" --dest "示例组/新背景"

# 移动或重命名入口，引用它的历史路径会失效
uv run python ../design/背景/tools/views.py move --entry "示例组/海边" --dest "示例组/傍晚海边"

# 仅移除指定入口，保留源。若集合已空，同时移除对应的集合定义
uv run python ../design/背景/tools/views.py remove --entry "示例组/傍晚海边"
~~~

预览中的 `references` 是操作后该源的引用总数，`removed_groups` 是会随操作移除的空集合。最后一个入口被移除后，源仍会出现在 `list` 的 `unused` 中。可用 `add --ref` 恢复引用。整个库至少保留一个入口。

应用时会同步清单与本机视图。遇到占用、重名、源缺失或错误链接会停止，不覆盖已有目录。修改后刷新 Web 目录，检查 Git 差异，将源、集合和清单一起提交。直接修改 YAML 后仍需执行下方的 generate。

## 构建与检查

在 refactor 下用项目的 Python 环境运行，Windows 和 Linux 通用。首次检出需要先安装 refactor 依赖。Web、每日批处理和 Hermes 容器脚本在启动时会自动同步视图。

~~~sh
# 拉取后补齐本机链接，重复执行时不动正确的链接
uv run python -m tags_machine_core.background_views sync ../design/背景
# 编辑集合或增删源后重新生成清单和视图
uv run python -m tags_machine_core.background_views generate ../design/背景
uv run python -m tags_machine_core.background_views validate ../design/背景
git -C ../design/背景 status --short
~~~

在背景子模块内提交 nodes、collections、background_view_manifest.json 及必要的工具。生成目录、锁和本机链接状态忽略。移动整个库时应在新路径做干净检出并同步。检测到未知目录或错误目标时，先检查并保护现有数据。手工删除 Windows 联接前先核实目标，禁止递归删除。

不支持链接的环境可将只读副本导出到一个全新的外部目录。发布副本只用于读取。

~~~sh
uv run python -m tags_machine_core.background_views export ../design/背景 --output ../.batch_runtime/export-v2/背景
~~~

## 更新与恢复

1. 先发布兼容的 refactor 与外层启动脚本，再发布背景库，最后更新 design 的背景指针和外层仓库的 design、refactor 指针。外层 start.sh 单独按 design 中的提交更新背景。服务器旧启动脚本首次运行前应先更新外层代码。
2. 本机停用背景任务与编辑，确认没有未保存的修改。保留背景子模块的 .git。更新命令要求完整提交号、干净工作区和全新的外部备份目录。它会按需 fetch，核对首轮路径与 Git 对象，保存旧提交、原文件与 Git bundle，快进并生成视图。备份目录中的 release.json 记录 previous。回退前先保存任何新增修改。
3. 切换后重启 Web、刷新浏览器并检查入口计数、单选和批处理。若需回退，先将自动更新指针恢复至对应旧版，暂停服务后用 rollback。它会先移除确认属于本库的链接，再恢复历史版本。保留所有备份直至实际任务验收。

~~~sh
# REVISION 为要安装的完整提交号，PREVIOUS 为备份中的 previous
uv run python -m tags_machine_core.background_views update ../design/背景 --revision "$REVISION" --output ../.batch_runtime/before-update
uv run python -m tags_machine_core.background_views rollback ../design/背景 --revision "$PREVIOUS" --output ../.batch_runtime/before-rollback
~~~
