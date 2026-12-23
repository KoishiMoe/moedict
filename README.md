# moedict
适用于 Gboard 简体中文的萌百词库

## 使用

### 方法一：刷入 Root 模块（推荐）
在 Release 下载最新的 `moedict-gboard-module.zip`，使用 Magisk、KernelSU 或 APatch 刷入后重启 Gboard 即可。

- 词库写入 `system_optional_dict_3_3`，不会覆盖个人词典、学习数据，也不受个人词典 10,000 条导入上限影响。
- 2 字及以下词条仅保留全拼匹配，避免九键下大量二字词简拼挤掉常用单字；3 字及以上词条支持全拼与简拼。
- 卸载模块时会自动移除该词库文件。

### 方法二：手动替换 `system_optional_dict_3_3`
1. 在 Release 下载最新的 `system_optional_dict_3_3`
2. 强行停止 Gboard
3. 复制到 `/data/user/0/com.google.android.inputmethod.latin/files/system_optional_dict_3_3`（或 `/data/data/...`）
4. 将文件所有者、SELinux 上下文对齐同目录，权限设为 `600`
5. 重新打开 Gboard

### 方法三：导入 `gboard.zip`
> [!NOTE]
> 新版 Gboard 对个人词典导入存在 10,000 条上限（按启用布局均分），仅建议无法使用 Root 的用户尝试。

* 在 Release 下载最新的 `gboard.zip`
* 打开 Gboard 设置 - 词典 - 个人词典 - 简体中文，点右上角导入，选择下载的 zip 文件，等待导入完成

### 方法四：导入 `PersonalDictionary.db`
> [!WARNING]
> 本方法需要 Root 权限，会覆盖现有的个人词典，且同样受新版 Gboard 的条数上限限制，不建议继续使用。
> 如果你之前使用这个方法安装了词库，并且现在想迁移到方法一，只需删除 `/data/data/com.google.android.inputmethod.latin/databases/PersonalDictionary.db` 然后刷入模块即可。

1. 在 Release 下载最新的 `PersonalDictionary.db`
2. 强行停止 Gboard
3. 使用支持 Root 的文件管理器打开 `/data/data/com.google.android.inputmethod.latin/databases`
4. （建议）备份现有的 `PersonalDictionary.db` 和 `PersonalDictionary.db-journal`
5. 替换 `PersonalDictionary.db` 并对齐同目录下其他文件的所有者和权限
6. 重新打开 Gboard 并在个人词典页面检查；如果不生效，你可能需要在个人词典里任意添加一个条目然后删除，来刷新缓存

## 自行编译与 CI

本地编译 `system_optional_dict_3_3`（需要已 Root 的设备或模拟器、JDK、`d8`、`frida` 与 `frida-tools`）：

```bash
python3 makesysdict.py moegirl.dict.yaml system_optional_dict_3_3 --freq 10 --token-cat 16 --raw-max-len 2
python3 makemodule.py system_optional_dict_3_3 moedict-gboard-module.zip
```

GitHub Actions 自动构建 `system_optional_dict_3_3` 和模块包需要在仓库 Secrets 中配置：
- `PRIVATE_ASSETS_REPO`：存放 Gboard `x86_64` 安装包（`.apkm` / `.xapk` / `.zip` / `.apk`）和 `gboard-zh-seed.tar.gz` 的私有仓库（Release tag 默认为 `assets`，可通过仓库变量 `PRIVATE_ASSETS_TAG` 修改）
- `PRIVATE_ASSETS_TOKEN`：仅对该私有仓库具备只读 `Contents` 权限的 PAT

未配置上述 Secrets 时，CI 会自动跳过 `system_optional_dict_3_3` 构建，仅发布 `gboard.zip` 与 `PersonalDictionary.db`。

## 来源

由 https://github.com/outloudvi/mw2fcitx 提供的萌百 fcitx5 词库经转换而来。

## License

代码使用 `Unlicense`，词库文件遵循上游许可。
