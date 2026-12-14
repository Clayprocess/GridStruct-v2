pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls.Basic
import "../components"

Rectangle {
    id: root
    color: g.canvas
    property bool expanded: false
    property bool tray: false
    property bool windows: false
    property bool feedback: false
    property string version
    property string hotkeyError
    property var packageInfo: ({})
    property var updateInfo: ({})
    readonly property string trayHint: "请从桌面右下角托盘图标打开「设置」修改。"
    readonly property var pages: [
        ["常规", "settings"], ["截图", "scan"], ["保存", "save"], ["文字识别", "scan-text"],
        ["快捷键", "keyboard"], ["离线翻译", "languages"], ["关于", "info"]
    ]
    property int page: 0
    readonly property string query: search.text.trim().toLowerCase()
    readonly property int contentTop: g.header + g.small
    readonly property int topInset: expanded ? g.caption : 0
    // Flow 只能把按钮移到下一行，单个最长按钮仍要留足空间。
    readonly property bool compact: width < g.navWidth + 2 * (g.margin + g.inset) + release.implicitWidth
    readonly property int sidebarWidth: compact ? g.comboMin + 2 * g.medium : g.navWidth
    readonly property int pageMargin: compact ? g.medium : g.margin
    signal save()
    signal cancel()

    function navigate(index) {
        search.clear()
        page = index
        scroll.contentY = 0
        navigation.itemAt(page).forceActiveFocus()
    }
    function ensureVisible(item) {
        let y = item.mapToItem(cards, 0, 0).y
        if (y < scroll.contentY + g.small)
            scroll.contentY = Math.max(0, y - g.small)
        else if (root.contentTop + y + item.height + g.small > scroll.contentY + scroll.availableHeight)
            scroll.contentY = root.contentTop + y + item.height + g.small - scroll.availableHeight
    }
    onQueryChanged: scroll.contentY = 0
    Keys.onEscapePressed: event => { if (!event.isAutoRepeat) cancel() }
    Keys.onReturnPressed: save()
    Keys.onEnterPressed: save()
    Shortcut { sequences: [StandardKey.Find]; onActivated: { search.forceActiveFocus(); search.selectAll() } }

    Rectangle {
        width: root.sidebarWidth
        height: parent.height
        color: g.sidebar
        Rectangle { anchors.right: parent.right; width: 1; height: parent.height; color: g.line }
        Flickable {
            id: sidebar
            objectName: "sidebar"
            x: g.medium
            y: Math.min(g.header, Math.max(root.topInset, actions.y - navItems.height - g.large))
            width: parent.width - 2 * x
            height: actions.y - g.small - y
            clip: true
            contentWidth: width
            contentHeight: navItems.height
            boundsBehavior: Flickable.StopAtBounds
            onHeightChanged: if (navigation.count) reveal(search.activeFocus ? search : navigation.itemAt(root.page))
            function reveal(item) {
                const top = item === navigation.itemAt(0) && item.y + item.height <= height ? 0 : item.y
                contentY = Math.max(0, Math.min(contentHeight - height, top, Math.max(contentY, item.y + item.height - height)))
            }
            ScrollBar.vertical: ScrollBar {
                width: g.tiny
                background: null
                contentItem: Rectangle { color: g.off; radius: width / 2 }
            }
            Column {
                id: navItems
                width: parent.width
                spacing: g.tiny
                GeminiSearchInput {
                    id: search
                    objectName: "search"
                    ToolTip.visible: hovered
                    ToolTip.text: "搜索设置 (Ctrl+F)"
                    onActiveFocusChanged: if (activeFocus) sidebar.contentY = 0
                    x: g.tiny
                    width: parent.width - 2 * x
                    Keys.onDownPressed: nextItemInFocusChain(true).forceActiveFocus(Qt.TabFocusReason)
                    Keys.onReturnPressed: nextItemInFocusChain(true).forceActiveFocus(Qt.TabFocusReason)
                    Keys.onEnterPressed: nextItemInFocusChain(true).forceActiveFocus(Qt.TabFocusReason)
                }
                Item { width: 1; height: g.tiny }
                Repeater {
                    id: navigation
                    model: root.pages
                    delegate: Button {
                        id: nav
                        required property int index
                        required property var modelData
                        objectName: "nav" + index
                        readonly property bool current: root.page === index
                        readonly property bool chosen: current && !root.query
                        focus: current
                        onActiveFocusChanged: if (activeFocus) sidebar.reveal(nav)
                        activeFocusOnTab: activeFocus || (current && !root.query)
                        hoverEnabled: true
                        width: parent.width
                        height: g.navHeight
                        padding: 0
                        Accessible.name: modelData[0]
                        Accessible.selected: chosen
                        ToolTip.visible: hovered
                        ToolTip.text: modelData[0] + " (↑ / ↓)"
                        background: Rectangle {
                            radius: g.navRadius
                            // 只过渡空闲、悬停、选中的程度，切主题时整条色阶与文字同步更新。
                            property real highlight: nav.chosen ? 2 : nav.hovered ? 1 : 0
                            Behavior on highlight { NumberAnimation { duration: g.duration; easing.type: Easing.OutCubic } }
                            color: highlight <= 1 ? Qt.tint(g.sidebar, Qt.alpha(g.hover, highlight))
                                                  : Qt.tint(g.hover, Qt.alpha(g.selected, highlight - 1))
                        }
                        contentItem: Row {
                            leftPadding: g.medium
                            spacing: g.medium
                            GeminiIcon {
                                objectName: "icon" + nav.index
                                anchors.verticalCenter: parent.verticalCenter
                                name: nav.modelData[1]
                            }
                            GeminiText { text: nav.modelData[0]; height: parent.height }
                        }
                        onClicked: root.navigate(index)
                        Keys.onUpPressed: root.navigate(Math.max(0, index - 1))
                        Keys.onDownPressed: root.navigate(Math.min(root.pages.length - 1, index + 1))
                        Keys.onReturnPressed: root.save()
                        Keys.onEnterPressed: root.save()
                        GeminiFocus { radius: g.navRadius + g.ring; anchors.margins: -g.ring }
                    }
                }
            }
        }
    }

    component Section: GeminiCard {
        required property int category
        query: root.query
        selected: root.page === category
        keywords: root.pages[category][0]
    }
    component Hotkey: ShortcutInput {
        width: Math.min(implicitWidth, parent.width)
        ToolTip.visible: hovered && width < implicitWidth
        ToolTip.text: text
        Component.onCompleted: {
            // 多个修饰键加“冲突未生效”可能超过整行，保留开头与状态，完整组合仍可悬停查看。
            contentItem.wrapMode = Text.NoWrap
            contentItem.elide = Text.ElideMiddle
        }
    }
    component Toggle: GeminiSwitch {
        id: toggle
        required property string label
        Accessible.name: label
        // 保留原来的点击热区，按桌面参考图绘制扁轨道和短胶囊滑块。
        indicator: Rectangle {
            anchors.verticalCenter: parent.verticalCenter
            anchors.right: parent.right
            width: g.switchHeight + g.medium
            height: g.switchHeight - 2 * g.tiny
            radius: height / 2
            color: toggle.checked ? g.accent : g.off
            Behavior on color { ColorAnimation { duration: g.duration; easing.type: Easing.OutCubic } }
            Rectangle {
                objectName: "thumb"
                width: g.switchWidth / 2
                height: parent.height - 2 * g.ring
                radius: height / 2
                y: g.ring
                x: g.ring + (parent.width - width - 2 * g.ring) * toggle.visualPosition
                color: g.white
                Behavior on x {
                    enabled: !toggle.down
                    NumberAnimation { duration: g.duration; easing.type: Easing.OutCubic }
                }
                Rectangle {
                    z: -1
                    y: 1
                    width: parent.width
                    height: parent.height
                    radius: height / 2
                    color: g.shadow
                }
            }
        }
    }
    Item {
        x: root.sidebarWidth
        width: parent.width - x
        height: parent.height
        Flickable {
            id: scroll
            objectName: "scroll"
            width: parent.width
            height: parent.height
            contentWidth: width
            readonly property real availableHeight: height - feedback.height
            contentHeight: root.contentTop + cards.height + g.small + feedback.height
            boundsBehavior: Flickable.StopAtBounds
            clip: true
            ScrollBar.vertical: ScrollBar {
                width: g.small
                background: null
                contentItem: Rectangle { color: g.off; radius: width / 2 }
            }
            // 固定在视口底部，搜索和滚动只影响设置行。底部留出同高空间，末行可完整滚入。
            Rectangle {
                id: feedback
                parent: scroll
                anchors.bottom: parent.bottom
                width: parent.width - root.pageMargin
                height: visible ? notice.height + g.medium : 0
                z: 1
                color: g.canvas
                readonly property bool busy: !!root.packageInfo.busy
                onBusyChanged: if (!busy) recent.restart()
                // 分组已按页码或搜索命中决定可见性，搜索时不能沿用之前的页码。
                visible: !!root.packageInfo.message && (packageSection.visible || busy || recent.running)
                Timer { id: recent; interval: 5000 }
                MouseArea { anchors.fill: parent }
                Column {
                    id: notice
                    x: root.pageMargin
                    y: g.medium
                    bottomPadding: g.tiny
                    width: parent.width - x
                    spacing: g.small
                    Rectangle {
                        objectName: "progress"
                        width: parent.width
                        height: g.tiny
                        radius: height / 2
                        visible: root.packageInfo.percent >= 0
                        color: g.off
                        Rectangle {
                            width: parent.width * (root.packageInfo.percent || 0) / 100
                            height: parent.height
                            radius: height / 2
                            color: g.accent
                        }
                    }
                    Flickable {
                        id: details
                        objectName: "packageDetails"
                        width: parent.width
                        height: Math.min(contentHeight, 3 * g.feedbackLineHeight)
                        contentWidth: width
                        contentHeight: result.implicitHeight
                        clip: true
                        boundsBehavior: Flickable.StopAtBounds
                        interactive: contentHeight > height
                        ScrollBar.vertical: ScrollBar {
                            width: g.small
                            anchors.right: parent.right
                            policy: details.interactive ? ScrollBar.AlwaysOn : ScrollBar.AlwaysOff
                            background: null
                            contentItem: Rectangle { color: g.off; radius: width / 2 }
                        }
                        GeminiText {
                            id: result
                            objectName: "packageResult"
                            width: details.width - g.medium
                            note: true
                            lineHeightMode: Text.FixedHeight
                            lineHeight: g.feedbackLineHeight
                            color: root.packageInfo.error ? g.error : g.note
                            text: root.packageInfo.message || ""
                            onTextChanged: details.contentY = 0
                        }
                    }
                }
            }
            Column {
                id: cards
                y: root.contentTop
                x: root.pageMargin
                width: parent.width - 2 * x
                spacing: g.large
                Section {
                    category: 0
                    GeminiRow {
                        title: "外观主题"
                        keywords: "浅色 深色 跟随系统"
                        GeminiPillCombo {
                            objectName: "theme"
                            Accessible.name: "外观主题"
                            model: ["浅色", "深色", "跟随系统"]
                            values: ["light", "dark", "system"]
                        }
                    }
                    GeminiRow {
                        title: "界面语言"
                        keywords: "跟随系统"
                        hint: "当前仅提供简体中文，更改后重启生效。"
                        GeminiPillCombo {
                            objectName: "language"
                            Accessible.name: "界面语言"
                            model: ["跟随系统", "简体中文"]
                            values: ["system", "zh_CN"]
                        }
                    }
                    GeminiRow {
                        title: "开机后自动启动"
                        hint: !root.tray ? root.trayHint : root.windows
                              ? "开机进入桌面后自动在托盘运行，随时可用快捷键。" : "仅 Windows 支持开机自启。"
                        Toggle { objectName: "autostart"; label: "开机后自动启动"; enabled: root.tray && root.windows }
                    }
                }
                Section {
                    category: 1
                    GeminiRow {
                        title: "截图时仅识别整个窗口"
                        keywords: "仅吸附窗口"
                        hint: "自动吸附窗口外框，不单独选中按钮、输入框等小元素。"
                        Toggle { objectName: "snapOnly"; label: "截图时仅识别整个窗口" }
                    }
                    GeminiRow {
                        title: "显示十字辅助线"
                        Toggle { objectName: "guides"; label: "显示十字辅助线" }
                    }
                    GeminiRow {
                        title: "标注工具共用颜色"
                        keywords: "高亮 高亮笔 荧光笔"
                        hint: "荧光笔保留独立颜色。"
                        Toggle { objectName: "sameColor"; label: "标注工具共用颜色" }
                    }
                    GeminiRow {
                        title: "退出截图前确认"
                        hint: "有未保存的修改时，退出截图或切换长截图前先确认。"
                        Toggle { objectName: "confirmExit"; label: "退出截图前确认" }
                    }
                }
                Section {
                    category: 2
                    GeminiRow {
                        id: folder
                        title: "保存目录"
                        keywords: "路径 浏览 图片文件夹"
                        stacked: true
                        TextField {
                            objectName: "directory"
                            Accessible.name: "保存目录"
                            placeholderText: "默认使用图片文件夹"
                            color: g.text
                            placeholderTextColor: g.note
                            font.pixelSize: g.bodySize
                            padding: g.tiny
                            leftPadding: g.medium
                            rightPadding: g.medium
                            width: folder.available < g.comboMin + browse.width + g.small
                                   ? folder.available : folder.available - browse.width - g.small
                            height: g.control
                            verticalAlignment: Text.AlignVCenter
                            background: Rectangle { color: g.pill; radius: height / 2 }
                            ToolTip.visible: hovered && text.length > 0
                            ToolTip.text: text
                            GeminiFocus { visible: parent.activeFocus }
                        }
                        GeminiPillButton { id: browse; objectName: "browse"; text: "浏览" }
                    }
                    GeminiRow {
                        title: "图片格式"
                        hint: "PNG 画质无损、适合文字与表格；JPG 体积更小、适合照片。"
                        GeminiPillCombo {
                            objectName: "format"
                            Accessible.name: "图片格式"
                            model: ["PNG", "JPG"]
                            values: ["png", "jpg"]
                        }
                    }
                }
                Section {
                    category: 3
                    keywords: "文字识别 OCR 文本识别"
                    GeminiRow {
                        title: "识别后直接复制文字"
                        hint: "跳过识别工作台，直接复制结果。本机识别，不上传图片。"
                        Toggle { objectName: "ocrCopy"; label: "识别后直接复制文字" }
                    }
                    GeminiRow {
                        title: "贴图后自动识别文字"
                        hint: "贴图后在后台识别，可划选或双击复制图中文字。"
                        Toggle { objectName: "ocrPin"; label: "贴图后自动识别文字" }
                    }
                }
                Section {
                    id: shortcuts
                    category: 4
                    function exitRecording() {
                        const target = root.query ? search : navigation.itemAt(category)
                        target.forceActiveFocus(Qt.TabFocusReason)
                    }
                    enabled: root.tray
                    keywords: "全局快捷键 全局热键"
                    GeminiRow {
                        title: "截图"
                        Hotkey {
                            objectName: "screenshot"
                            Accessible.name: "截图快捷键"
                            onCancelled: shortcuts.exitRecording()
                        }
                    }
                    GeminiRow {
                        title: "剪贴板贴图"
                        keywords: "清除 贴出剪贴板内容"
                        Hotkey {
                            id: pinKey
                            objectName: "pin"
                            Accessible.name: "剪贴板贴图快捷键"
                            onCancelled: shortcuts.exitRecording()
                        }
                        GeminiPillButton { glyph: "trash"; text: "清除"; enabled: !!pinKey.sequence; onClicked: pinKey.clear() }
                    }
                    GeminiRow {
                        title: "识别文档"
                        hint: "推荐 Ctrl+Alt+D"
                        keywords: "清除"
                        Hotkey {
                            id: document
                            objectName: "document"
                            Accessible.name: "识别文档快捷键"
                            onCancelled: shortcuts.exitRecording()
                        }
                        GeminiPillButton { glyph: "trash"; text: "清除"; enabled: !!document.sequence; onClicked: document.clear() }
                    }
                    GeminiRow {
                        title: "划词翻译"
                        keywords: "清除 选中 翻译"
                        Hotkey {
                            id: selectionKey
                            objectName: "selection"
                            Accessible.name: "划词翻译快捷键"
                            onCancelled: shortcuts.exitRecording()
                        }
                        GeminiPillButton { glyph: "trash"; text: "清除"; enabled: !!selectionKey.sequence; onClicked: selectionKey.clear() }
                    }
                    GeminiRow {
                        title: "全局快捷键"
                        keywords: "恢复默认"
                        hint: !root.tray ? root.trayHint : "点击按键框后按下新快捷键。保存后生效，冲突时保留原设置。"
                        stacked: true
                        GeminiPillButton { objectName: "reset"; text: "恢复默认" }
                    }
                }
                GeminiText {
                    width: parent.width
                    visible: root.hotkeyError.length > 0 && shortcuts.visible
                    color: g.error
                    text: root.hotkeyError
                }
                Section {
                    category: 5
                    readonly property string unavailable: !root.tray ? root.trayHint
                        : !root.windows ? "仅 Windows 支持划词翻译。" : ""
                    id: selectionSection
                    objectName: "selectionSection"
                    GeminiRow {
                        title: "选中文字后显示翻译图标"
                        keywords: "自动悬浮 双击 拖选 划词后显示翻译圆标 自动划词"
                        hint: selectionSection.unavailable || "点击图标翻译选中文字，不改动剪贴板。"
                        Toggle {
                            objectName: "selectionAuto"
                            label: "选中文字后显示翻译图标"
                            enabled: root.tray && root.windows
                        }
                    }
                    GeminiRow {
                        title: "兼容更多应用的取词模式"
                        keywords: "划词翻译 Ctrl+C 微信 复制 剪贴板兼容取词"
                        hint: selectionSection.unavailable || "默认关闭。按快捷键无法直接取词时，临时复制并尝试还原剪贴板。内容可能留在剪贴板历史中。"
                        Toggle {
                            objectName: "selectionClipboard"
                            label: "兼容更多应用的取词模式"
                            enabled: root.tray && root.windows
                        }
                    }
                }
                Section {
                    id: packageSection
                    category: 5
                    GeminiRow {
                        id: offline
                        title: "离线翻译包（中英互译） · " + (root.packageInfo.status || "")
                        hint: "约 1 GB，本机离线运行。仅点击下载时连接 GitHub。"
                        keywords: "扩展包 离线包 中英互译扩展包 下载 继续下载 取消 清除 ZIP 导入 安装"
                        stacked: true
                        Column {
                            width: offline.available
                            spacing: g.medium
                            Flow {
                                width: parent.width
                                spacing: g.small
                                GeminiPillButton {
                                    objectName: "download"
                                    glyph: root.packageInfo.downloading ? "stop" : "download"
                                    text: root.packageInfo.download || "下载翻译包"
                                    enabled: !!root.packageInfo.canDownload
                                }
                                GeminiPillButton {
                                    objectName: "importZip"
                                    text: "导入本地 ZIP"
                                    enabled: !root.packageInfo.busy
                                }
                            }
                            GeminiPillButton {
                                objectName: "discard"
                                glyph: "trash"
                                text: "清除未完成的下载"
                                visible: !!root.packageInfo.clearable
                            }
                        }
                    }
                    GeminiRow {
                        title: "启动后自动准备离线翻译"
                        keywords: "启动后延迟预热离线翻译"
                        hint: root.tray ? "默认关闭。提前加载可加快首次翻译，空闲 5 分钟后释放内存。" : root.trayHint
                        Toggle { objectName: "warmup"; label: "启动后自动准备离线翻译"; enabled: root.tray }
                    }
                    GeminiRow {
                        title: "管理离线翻译包"
                        hint: "操作立即生效，取消设置无法撤销。释放内存会中断翻译。"
                        keywords: "卸载 扩展包 离线包"
                        stacked: true
                        GeminiPillButton { id: release; objectName: "release"; glyph: "memory-release"; text: "释放翻译内存"; enabled: !root.packageInfo.busy }
                        GeminiPillButton { objectName: "uninstall"; glyph: "trash"; text: "卸载翻译包"; enabled: !!root.packageInfo.canUninstall }
                    }
                    GeminiRow {
                        title: "存储与许可"
                        hint: "保存在应用数据目录的 translation 文件夹，内附许可。"
                    }
                }
                Section {
                    category: 6
                    keywords: "关于 GridStruct-V2 应用更新 版本更新 检查更新 更新源地址"
                    GeminiRow {
                        id: updateRow
                        objectName: "updateRow"
                        title: "应用更新"
                        height: implicitHeight + (updateProgress.visible ? g.large : 0)
                        hint: "GridStruct-V2  " + root.version + " · Windows 便携版"
                              + (root.updateInfo.message ? "\n" + root.updateInfo.message : "")
                        keywords: "当前版本 下载并更新 立即重启更新"
                        GeminiPillButton {
                            id: updateButton
                            objectName: "update"
                            text: root.updateInfo.action || "检查更新"
                            primary: !!root.updateInfo.primary
                            ToolTip.visible: hovered && !!root.updateInfo.size
                            ToolTip.text: root.updateInfo.size || ""
                        }
                        Rectangle {
                            id: updateProgress
                            parent: updateRow
                            objectName: "updateProgress"
                            readonly property real value: root.updateInfo.progress || 0
                            visible: root.updateInfo.progress !== undefined
                            x: updateRow.inset
                            y: updateRow.height - height - g.medium
                            width: updateRow.available
                            height: g.tiny
                            radius: height / 2
                            color: g.off
                            Rectangle {
                                width: parent.width * parent.value
                                height: parent.height
                                radius: height / 2
                                color: g.note
                                Behavior on width { NumberAnimation { duration: g.duration; easing.type: Easing.OutCubic } }
                            }
                        }
                    }
                    GeminiRow {
                        id: sourceRow
                        title: "更新源地址"
                        keywords: "HTTPS manifest.json Cloudflare"
                        stacked: true
                        TextField {
                            objectName: "updateSource"
                            Accessible.name: sourceRow.title
                            placeholderText: "留空使用默认更新源"
                            color: g.text
                            placeholderTextColor: g.note
                            font.pixelSize: g.bodySize
                            padding: g.tiny
                            leftPadding: g.medium
                            rightPadding: g.medium
                            width: sourceRow.available
                            height: g.control
                            verticalAlignment: Text.AlignVCenter
                            background: Rectangle { color: g.pill; radius: height / 2 }
                            GeminiFocus { visible: parent.activeFocus }
                        }
                    }
                }
                Section {
                    category: 6
                    GeminiRow {
                        title: "帮助"
                        hint: "截图、贴图、文字与表格识别均在本机离线处理，不上传数据。"
                        keywords: "使用说明"
                        GeminiPillButton { objectName: "help"; text: "使用说明" }
                    }
                    GeminiRow {
                        objectName: "feedbackRow"
                        title: "反馈问题"
                        keywords: "复制反馈模板 打开 Teams"
                        hint: root.feedback ? "在公司 Teams 中编辑并发送。无法登录时，可复制模板另行反馈。" : "未配置 Teams 接收人，可复制模板后发送给工具维护人。"
                        stacked: true
                        GeminiPillButton { objectName: "teams"; text: "打开 Teams"; enabled: root.feedback }
                        GeminiPillButton { objectName: "copy"; text: "复制反馈模板" }
                    }
                }
            }
        }
        // 让内容滚到标题背后。上方保持不透明，原生窗口按钮与页名下方都不透字。
        Rectangle {
            objectName: "fade"
            width: parent.width - g.small
            height: g.header
            gradient: Gradient {
                GradientStop { position: 0; color: g.canvas }
                GradientStop { position: g.caption / g.header; color: g.canvas }
                GradientStop { position: (g.caption + g.small) / g.header; color: Qt.alpha(g.canvas, 0.80) }
                GradientStop { position: (g.header - g.small) / g.header; color: Qt.alpha(g.canvas, 0.20) }
                GradientStop { position: 1; color: Qt.alpha(g.canvas, 0) }
            }
            MouseArea { width: parent.width; height: g.caption }
            GeminiText {
                objectName: "pageTitle"
                x: root.pageMargin
                height: g.caption + g.medium
                text: root.query ? "搜索结果" : root.pages[root.page][0]
                font.pixelSize: g.titleSize
                font.weight: Font.DemiBold
            }
        }
        GeminiText {
            objectName: "empty"
            anchors.centerIn: parent
            text: "未找到相关设置"
            visible: !!root.query && !cards.visibleChildren.length
            color: g.note
        }
    }
    // 保留正文之后的键盘访问顺序，按钮在左栏底部，不占右栏滚动空间。
    Grid {
        id: actions
        columns: root.compact ? 1 : 2
        x: Math.round((root.sidebarWidth - width) / 2)
        anchors.bottom: parent.bottom
        anchors.bottomMargin: g.large
        spacing: g.small
        GeminiPillButton {
            objectName: "cancel"
            ToolTip.visible: hovered
            ToolTip.text: "取消 (Esc)"
            width: root.compact ? sidebar.width : implicitWidth
            text: "取消"
            onClicked: root.cancel()
        }
        GeminiPillButton {
            objectName: "save"
            ToolTip.visible: hovered
            ToolTip.text: "保存设置 (Enter)"
            width: root.compact ? sidebar.width : implicitWidth
            text: "保存设置"
            primary: !(updateButton.visible && updateButton.primary)
            onClicked: root.save()
        }
    }
    MouseArea {
        objectName: "dragArea"
        width: root.width - g.captionButtons
        height: root.topInset
    }
}
