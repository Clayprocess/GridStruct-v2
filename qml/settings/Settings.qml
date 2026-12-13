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
    readonly property string trayHint: "请在托盘的「设置」中修改。"
    readonly property var pages: [
        ["常规", "settings"], ["截图", "scan"], ["保存", "save"], ["文字识别", "scan-text"],
        ["快捷键", "keyboard"], ["离线翻译", "languages"], ["关于", "info"]
    ]
    property int page: 0
    readonly property string query: search.text.trim().toLowerCase()
    readonly property int topInset: expanded ? g.caption : 0
    // Flow 只能把按钮移到下一行，单个最长按钮仍要留足空间。
    readonly property bool compact: width < g.navWidth + 2 * (g.margin + g.inset) + release.implicitWidth
    readonly property int sidebarWidth: compact ? g.comboMin + 2 * g.medium : g.navWidth
    readonly property int pageMargin: compact ? g.medium : g.margin
    signal save()
    signal cancel()
    signal moveWindow()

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
        else if (g.header + y + item.height + g.small > scroll.contentY + scroll.availableHeight)
            scroll.contentY = g.header + y + item.height + g.small - scroll.availableHeight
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
                        background: Rectangle {
                            radius: g.navRadius
                            color: nav.chosen ? g.selected : nav.hovered ? g.hover : g.clear
                            Behavior on color { ColorAnimation { duration: g.duration; easing.type: Easing.OutCubic } }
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
            // 多个修饰键加“未启用”可能超过整行，保留开头与状态，完整组合仍可悬停查看。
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
            contentHeight: g.header + cards.height + g.small + feedback.height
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
                y: g.header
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
                        hint: "目前仅支持简体中文，更改后重启生效。"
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
                              ? "登录 Windows 后即可使用全局快捷键。" : "仅 Windows 支持开机自启。"
                        Toggle { objectName: "autostart"; label: "开机后自动启动"; enabled: root.tray && root.windows }
                    }
                }
                Section {
                    category: 1
                    GeminiRow {
                        title: "仅吸附窗口"
                        hint: "自动框选整个窗口，忽略按钮和输入框等控件。"
                        Toggle { objectName: "snapOnly"; label: "仅吸附窗口" }
                    }
                    GeminiRow {
                        title: "显示十字辅助线"
                        Toggle { objectName: "guides"; label: "显示十字辅助线" }
                    }
                    GeminiRow {
                        title: "标注工具共用颜色"
                        hint: "高亮笔保留自己的颜色。"
                        Toggle { objectName: "sameColor"; label: "标注工具共用颜色" }
                    }
                    GeminiRow {
                        title: "退出截图前确认"
                        hint: "有未保存的标注或文字修改时，按 Esc、关闭、退出托盘或改做长截图前先询问。"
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
                        hint: "PNG 保留原图细节，JPG 文件更小，适合照片。"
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
                    keywords: "文字识别 OCR"
                    GeminiRow {
                        title: "识别后直接复制文字"
                        hint: "跳过复核窗口。识别在本机完成，不上传图片。"
                        Toggle { objectName: "ocrCopy"; label: "识别后直接复制文字" }
                    }
                    GeminiRow {
                        title: "贴图后自动识别文字"
                        hint: "先显示贴图，再在后台识别。完成后可滑选或双击复制文字。"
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
                    keywords: "全局快捷键 热键"
                    GeminiRow {
                        title: "截图"
                        Hotkey {
                            objectName: "screenshot"
                            Accessible.name: "截图快捷键"
                            onCancelled: shortcuts.exitRecording()
                        }
                    }
                    GeminiRow {
                        title: "识别文档"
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
                        hint: !root.tray ? root.trayHint : "点击快捷键后按下新组合，保存后生效。组合被占用时保留原快捷键。识别文档默认不设快捷键，可从托盘打开。"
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
                        : !root.windows ? "仅 Windows 支持桌面划词翻译。" : ""
                    id: selectionSection
                    objectName: "selectionSection"
                    GeminiRow {
                        title: "划词后显示翻译圆标"
                        keywords: "自动悬浮 双击 拖选"
                        hint: selectionSection.unavailable || "拖选或双击选词后，点击圆标翻译。自动划词只通过 Windows UIA 读取选区，不访问剪贴板。"
                        Toggle {
                            objectName: "selectionAuto"
                            label: "划词后显示翻译圆标"
                            enabled: root.tray && root.windows
                        }
                    }
                    GeminiRow {
                        title: "允许剪贴板兼容取词"
                        keywords: "划词翻译 Ctrl+C 微信 复制 兜底"
                        hint: selectionSection.unavailable || "默认关闭，仅按热键且常规读取为空时使用；极少数锁定剪贴板或延迟写入的应用可能影响恢复。模拟 Ctrl+C 复制的文字可能留在系统剪贴板历史中。"
                        Toggle {
                            objectName: "selectionClipboard"
                            label: "允许剪贴板兼容取词"
                            enabled: root.tray && root.windows
                        }
                    }
                }
                Section {
                    id: packageSection
                    category: 5
                    GeminiRow {
                        id: offline
                        title: "中英互译扩展包 · " + (root.packageInfo.status || "")
                        hint: "Hy-MT3 1.8B v2，约 1 GB，使用本机 CPU。仅点击下载时连接 GitHub。"
                        keywords: "下载 继续下载 取消 清除 ZIP 导入 安装"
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
                                    text: root.packageInfo.download || "下载扩展包"
                                    enabled: !!root.packageInfo.canDownload
                                }
                                GeminiPillButton {
                                    objectName: "importZip"
                                    text: "从 ZIP 导入"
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
                        title: "启动后延迟预热离线翻译"
                        hint: root.tray ? "默认关闭。下次托盘启动后加载模型，识别忙时跳过，空闲 5 分钟后释放。" : root.trayHint
                        Toggle { objectName: "warmup"; label: "启动后延迟预热"; enabled: root.tray }
                    }
                    GeminiRow {
                        title: "管理扩展包"
                        hint: "操作立即生效，取消设置不会撤销。释放内存会停止两个入口正在进行的翻译。"
                        keywords: "卸载"
                        stacked: true
                        GeminiPillButton { id: release; objectName: "release"; glyph: "memory-release"; text: "立即释放翻译内存"; enabled: !root.packageInfo.busy }
                        GeminiPillButton { objectName: "uninstall"; glyph: "trash"; text: "卸载扩展包"; enabled: !!root.packageInfo.canUninstall }
                    }
                    GeminiRow {
                        title: "存储与许可"
                        hint: "存放在 user-data/translation/。\n许可见包内 LICENSE-MODEL.txt 和 LICENSE-RUNTIME.txt。"
                    }
                }
                Section {
                    category: 6
                    GeminiRow {
                        title: "GridStruct-V2"
                        hint: root.version + " · Windows 便携版"
                        keywords: "当前版本"
                    }
                    GeminiRow {
                        title: "帮助"
                        hint: "截图、贴图与中英文 OCR 均在本机处理。"
                        keywords: "使用说明"
                        GeminiPillButton { objectName: "help"; text: "使用说明" }
                    }
                    GeminiRow {
                        objectName: "feedbackRow"
                        title: "反馈问题"
                        keywords: "复制反馈模板 打开 Teams"
                        hint: root.feedback ? "在公司 Teams 中编辑并发送。无法登录时，可复制模板另行反馈。" : "尚未配置有效的 Teams 收件人，可复制模板后交给维护者。"
                        stacked: true
                        GeminiPillButton { objectName: "teams"; text: "打开 Teams"; enabled: root.feedback }
                        GeminiPillButton { objectName: "copy"; text: "复制反馈模板" }
                    }
                    GeminiRow {
                        title: "版本更新"
                        hint: "确认后在浏览器中打开发布页。"
                        keywords: "检查更新"
                        GeminiPillButton { objectName: "update"; text: "检查更新" }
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
            text: "没有匹配的设置"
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
            width: root.compact ? sidebar.width : implicitWidth
            text: "取消"
            onClicked: root.cancel()
        }
        GeminiPillButton {
            objectName: "save"
            width: root.compact ? sidebar.width : implicitWidth
            text: "保存设置"
            primary: true
            onClicked: root.save()
        }
    }
    MouseArea {
        objectName: "dragArea"
        width: root.width - g.captionButtons
        height: root.topInset
        onPressed: root.moveWindow()
    }
}
