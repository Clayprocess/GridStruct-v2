pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls.Basic
import "../components"

Rectangle {
    id: root
    color: g.canvas
    property bool rounded: false
    radius: rounded ? g.cardRadius : 0
    property int scrollExtent
    property int scrollMin
    property string hotkeyField
    property string defaultSource
    property bool advancedOpen: false
    property string sourceError
    onSourceErrorChanged: if (sourceError) advancedOpen = true
    property bool tray: false
    property bool windows: false
    property bool feedback: false
    property string version
    property string hotkeyError
    property var packageInfo: ({})
    property var glossaryFiles: []
    property int glossaryTotal: 0
    property int glossaryEnabledFiles: 0
    property bool glossaryBuiltinFinanceEnabled: false
    property int glossaryBuiltinFinanceEntries: 543
    property bool glossaryEnabled: false
    signal glossaryImportRequested()
    signal glossaryOpenRequested()
    signal glossaryReloadRequested()
    signal glossaryFileToggled(string name, bool enabled)
    signal glossaryFileDeleteRequested(string name)
    signal glossaryBuiltinToggled(bool enabled)
    property var updateInfo: ({})
    readonly property string trayHint: "请从桌面右下角托盘图标打开「设置」修改。"
    readonly property var pages: [
        ["常规", "settings"], ["截图", "scan"], ["保存", "save"], ["文字识别", "scan-text"],
        ["快捷键", "keyboard"], ["离线翻译", "languages"], ["关于", "info"]
    ]
    property int page: 0
    readonly property string query: search.text.trim().toLowerCase()
    readonly property int contentTop: g.header + g.small
    // 两栏共用完整的拖动区，搜索框从 FramelessChrome 的按钮和上下留白之后开始。
    readonly property int topInset: g.control + 2 * g.small
    // 给蓝色聚焦环（外扩 2 * g.ring）额外留 2px 抗锯齿余量，不被 Flickable 裁平。
    readonly property int ringPad: 2 * g.ring + 2
    // Flow 只能把按钮移到下一行，单个最长按钮仍要留足空间。
    readonly property bool compact: width < g.navWidth + 2 * (g.margin + g.inset) + release.implicitWidth
    readonly property int sidebarWidth: compact ? g.comboMin + 2 * g.medium : g.navWidth
    readonly property int pageMargin: compact ? g.medium : g.margin
    signal dismiss()

    component AppScrollBar: ScrollBar {
        id: bar
        width: root.scrollExtent
        minimumSize: Math.min(1, root.scrollMin / Math.max(1, height))
        policy: size < 1 ? ScrollBar.AlwaysOn : ScrollBar.AlwaysOff
        padding: 0
        hoverEnabled: true
        background: null
        contentItem: Rectangle {
            color: bar.hovered || bar.pressed ? g.note : g.scrollThumb
            radius: width / 2
        }
    }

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
    Keys.onEscapePressed: event => { if (!event.isAutoRepeat) dismiss() }
    Shortcut { sequences: [StandardKey.Find]; onActivated: { search.forceActiveFocus(); search.selectAll() } }

    // Windows 11 由 DWM 裁整窗，只有自绘阴影时才给左侧留圆角。
    Rectangle {
        color: g.sidebar
        radius: root.radius
        width: root.sidebarWidth
        height: parent.height
        Rectangle {
            anchors.right: parent.right
            width: parent.radius
            height: parent.height
            color: g.sidebar
        }
        Rectangle { anchors.right: parent.right; width: 1; height: parent.height; color: g.line }
        Flickable {
            id: sidebar
            objectName: "sidebar"
            x: g.medium - g.ring - 2
            y: root.topInset - root.ringPad
            width: parent.width - 2 * x
            height: parent.height - g.medium - y
            clip: true
            contentWidth: width
            contentHeight: navItems.height
            boundsBehavior: Flickable.StopAtBounds
            onHeightChanged: if (navigation.count) reveal(search.activeFocus ? search : navigation.itemAt(root.page))
            function reveal(item) {
                const top = item === navigation.itemAt(0) && item.y + item.height <= height ? 0 : item.y - root.ringPad
                const bottom = item.y + item.height + root.ringPad
                contentY = Math.max(0, Math.min(contentHeight - height, top, Math.max(contentY, bottom - height)))
            }
            ScrollBar.vertical: AppScrollBar {}
            Column {
                id: navItems
                width: parent.width
                topPadding: root.ringPad
                bottomPadding: root.ringPad
                spacing: g.tiny
                GeminiSearchInput {
                    id: search
                    objectName: "search"
                    ToolTip.visible: hovered
                    ToolTip.text: "搜索设置 (Ctrl+F)"
                    onActiveFocusChanged: if (activeFocus) sidebar.contentY = 0
                    x: root.ringPad + 2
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
                        // 由 navigate 在松开鼠标后移交焦点，避免按下时的保存错误框打断切页。
                        focusPolicy: Qt.TabFocus
                        focus: current
                        onActiveFocusChanged: if (activeFocus) sidebar.reveal(nav)
                        activeFocusOnTab: activeFocus || (current && !root.query)
                        hoverEnabled: true
                        x: g.ring + 2
                        width: parent.width - 2 * x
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
                        Keys.onReturnPressed: root.navigate(index)
                        Keys.onEnterPressed: root.navigate(index)
                        GeminiFocus { radius: g.navRadius + g.ring; anchors.margins: -g.ring }
                    }
                }
            }
        }
    }

    component FooterLink: AbstractButton {
        hoverEnabled: true
        Keys.onReturnPressed: clicked()
        Keys.onEnterPressed: clicked()
        contentItem: GeminiText {
            text: parent.text
            note: true
            font.underline: true
            color: parent.hovered ? g.text : g.note
        }
        GeminiFocus {}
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
            ScrollBar.vertical: AppScrollBar {
                objectName: "pageScrollBar"
                parent: scroll.parent
                anchors.right: parent.right
                anchors.rightMargin: g.tiny
                anchors.top: parent.top
                anchors.topMargin: root.topInset
                anchors.bottom: parent.bottom
                anchors.bottomMargin: g.large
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
                visible: !!root.packageInfo.message && (packageSection.visible || preparation.visible || busy || recent.running)
                Timer { id: recent; interval: 5000 }
                MouseArea { anchors.fill: parent }
                Column {
                    id: notice
                    x: root.pageMargin
                    y: g.medium
                    bottomPadding: g.small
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
                            color: g.note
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
                        ScrollBar.vertical: AppScrollBar {}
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
                        hint: "PNG 无损，适合文字和表格。JPG 更小，适合照片。"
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
                    function hintFor(name, fallback = "") {
                        return root.hotkeyField === name && root.hotkeyError ? root.hotkeyError : fallback
                    }
                    function exitRecording() {
                        const target = root.query ? search : navigation.itemAt(category)
                        target.forceActiveFocus(Qt.TabFocusReason)
                    }
                    enabled: root.tray
                    keywords: "全局快捷键 全局热键"
                    GeminiRow {
                        title: "截图"
                        hint: shortcuts.hintFor("screenshot")
                        Hotkey {
                            objectName: "screenshot"
                            Accessible.name: "截图快捷键"
                            onCancelled: shortcuts.exitRecording()
                        }
                    }
                    GeminiRow {
                        title: "剪贴板贴图"
                        hint: shortcuts.hintFor("pin")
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
                        title: "隐藏或显示全部贴图"
                        hint: shortcuts.hintFor("toggle_pins")
                        keywords: "清除 隐显"
                        Hotkey {
                            id: togglePinsKey
                            objectName: "toggle_pins"
                            Accessible.name: "隐藏或显示全部贴图快捷键"
                            onCancelled: shortcuts.exitRecording()
                        }
                        GeminiPillButton { glyph: "trash"; text: "清除"; enabled: !!togglePinsKey.sequence; onClicked: togglePinsKey.clear() }
                    }
                    GeminiRow {
                        title: "录制区域"
                        hint: shortcuts.hintFor("record")
                        keywords: "清除 录屏"
                        Hotkey {
                            id: recordKey
                            objectName: "record"
                            Accessible.name: "录制区域快捷键"
                            onCancelled: shortcuts.exitRecording()
                        }
                        GeminiPillButton { glyph: "trash"; text: "清除"; enabled: !!recordKey.sequence; onClicked: recordKey.clear() }
                    }
                    GeminiRow {
                        title: "识别文档"
                        hint: shortcuts.hintFor("document", "推荐 Ctrl+Alt+D")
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
                        hint: shortcuts.hintFor("selection")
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
                        hint: !root.tray ? root.trayHint : shortcuts.hintFor("reset", "点击按键框后按下新快捷键。立即生效，冲突时保留原设置。")
                        stacked: true
                        GeminiPillButton { objectName: "reset"; text: "恢复默认" }
                    }
                }
                Section {
                    category: 4
                    GeminiRow {
                        id: guide
                        title: "窗口内快捷键速查"
                        keywords: "截图 贴图 识别工作台 划词"
                        property bool expanded: false
                        MouseArea {
                            parent: guide
                            anchors.fill: parent
                            z: -1
                            onClicked: guide.expanded = !guide.expanded
                        }
                        GeminiPillButton {
                            objectName: "shortcutGuide"
                            text: guide.expanded ? "收起" : "展开"
                            Accessible.name: text + guide.title
                            onClicked: guide.expanded = !guide.expanded
                        }
                    }
                    Repeater {
                        model: guide.expanded ? [
                            ["截图", "1–7 选工具，连按循环 · O 快捷识别 · T 工作台 · P 贴图 · L 长截图\n几何下拉含聚光灯、局部放大镜 · 马赛克下拉含智能脱敏、同类打码\n框选前 WASD 移光标 · 框选后 WASD 移选区 · 双击边框去白边\nShift+WASD 内收 · Alt+WASD 外扩\n方向键移动 · Shift+方向键内收 · Ctrl+方向键外扩\n, / . 回看前后截图 · Ctrl+A 选屏或全选标注\nR 重复选区 · C 取色 · Shift 切换格式 · Shift+R 录制选区\nCtrl+C / Enter 复制 · Ctrl+S 保存 · Esc 退出\nCtrl+Z 撤销 · Ctrl+Y / Ctrl+Shift+Z 重做 · Delete / Backspace 删除标注"],
                            ["贴图", "T 置顶 · L 锁定 · Space 标注 · 1 / 2 左旋 / 右旋\n格内滑选文字 · 跨格拖选后 Ctrl+C 复制到 Excel\nShift 拖选格 · Ctrl 点选增减 · Shift+双击 折叠或展开\nCtrl+C 复制 · Ctrl+S 保存 · Ctrl+0 原始大小 · Esc 关闭"],
                            ["识别工作台", "Ctrl+1 原图 · Ctrl+2 结果 · Ctrl+3 译文 · Ctrl+Tab 切换模式\nAlt+← 上一页 · Alt+→ 下一页 · Ctrl+O 打开 · Ctrl+S 导出\nCtrl+Z 撤销 · Ctrl+Y 重做 · F8 下一处待核对\n选格时 Delete / Backspace 清空内容 · Ctrl+D 向下填充\n右键行列头删除行列 · 双击列头边线适宽\n原图中 Delete 删除选中的表格线或框"],
                            ["划词", "Ctrl+C 复制选中文字 · Esc 关闭译文卡"]
                        ] : []
                        delegate: GeminiRow {
                            required property var modelData
                            title: modelData[0]
                            hint: modelData[1]
                            visible: guide.matches
                        }
                    }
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
                        hint: selectionSection.unavailable || "快捷键取词失败时临时复制并尝试还原，内容可能留在剪贴板历史中。"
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
                        objectName: "packageRow"
                        title: "离线翻译包（中英互译） · " + (root.packageInfo.status || "")
                        hint: "约 1 GB，安装后可离线使用。仅点击下载时联网。"
                        keywords: "扩展包 离线包 中英互译扩展包 下载 继续下载 取消 清除 ZIP 导入 安装"
                        stacked: true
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
                        GeminiPillButton {
                            objectName: "discard"
                            glyph: "trash"
                            text: "清除未完成的下载"
                            visible: !!root.packageInfo.clearable
                        }
                    }
                    GeminiRow {
                        title: "管理离线翻译包"
                        hint: "释放内存会中断正在进行的翻译。"
                        keywords: "卸载 扩展包 离线包"
                        stacked: true
                        GeminiPillButton { id: release; objectName: "release"; glyph: "memory-release"; text: "释放翻译内存"; enabled: !root.packageInfo.busy }
                        GeminiPillButton { objectName: "uninstall"; glyph: "trash"; text: "卸载翻译包"; enabled: !!root.packageInfo.canUninstall }
                    }
                }
                Section {
                    id: preparation
                    category: 5
                    GeminiRow {
                        title: "启动后自动准备离线翻译"
                        keywords: "启动后延迟预热离线翻译"
                        hint: root.tray ? "默认关闭。提前加载可加快首次翻译，空闲 5 分钟后释放内存。" : root.trayHint
                        Toggle { objectName: "warmup"; label: "启动后自动准备离线翻译"; enabled: root.tray }
                    }
                    GeminiRow {
                        title: "存储与许可"
                        hint: "保存在应用数据目录的 translation 文件夹，内附许可。"
                    }
                }
                Section {
                    category: 5
                    GeminiRow {
                        title: "表格术语表"
                        keywords: "表格 术语 词表 glossary 翻译 单元格 直出 本地"
                        hint: "仅用于表格单元格整格精确直出，不影响段落翻译；词表保存在本地应用数据目录。"
                        Toggle { objectName: "glossaryEnabled"; label: "启用表格术语表" }
                    }
                    GeminiRow {
                        title: "内置财会与银行常用术语"
                        keywords: "内置术语 财会术语 银行术语 finance accounting banking"
                        hint: "543 条，随版本更新，默认关闭；本地导入词表优先级更高。"
                        Toggle { objectName: "glossaryBuiltinFinance"; label: "启用内置财会与银行常用术语" }
                    }
                    GeminiRow {
                        title: "管理表格术语表"
                        keywords: "导入 打开目录 重新加载 TSV CSV TXT"
                        GeminiPillButton {
                            objectName: "glossaryImport"
                            text: "导入词表"
                            primary: true
                            onClicked: root.glossaryImportRequested()
                        }
                        GeminiPillButton { objectName: "glossaryOpen"; text: "打开目录"; onClicked: root.glossaryOpenRequested() }
                        GeminiPillButton { objectName: "glossaryReload"; text: "重新加载"; onClicked: root.glossaryReloadRequested() }
                    }
                    GeminiRow {
                        objectName: "glossarySummary"
                        visible: root.glossaryEnabled && root.glossaryTotal > 0
                        title: root.glossaryBuiltinFinanceEnabled
                            ? (root.glossaryEnabledFiles > 0
                                ? "已启用内置 + " + root.glossaryEnabledFiles + " 份本地词表，共 " + root.glossaryTotal + " 条"
                                : "已启用内置词表（" + root.glossaryBuiltinFinanceEntries + " 条）")
                            : "已启用 " + root.glossaryEnabledFiles + " 份词表，共 " + root.glossaryTotal + " 条"
                        hint: "命中表格单元格时直接使用词表译文。"
                    }
                    GeminiRow {
                        objectName: "glossaryFiles"
                        visible: root.glossaryFiles.length > 0
                        title: "已加载词表"
                        stacked: true
                        Column {
                            width: parent.width
                            spacing: g.tiny
                            Repeater {
                                model: root.glossaryFiles
                                delegate: Rectangle {
                                    required property var modelData
                                    width: parent.width
                                    height: g.control
                                    color: g.card
                                    Row {
                                        anchors.fill: parent
                                        spacing: g.small
                                        GeminiText {
                                            width: parent.width - toggle.width - remove.width - 2 * g.small
                                            text: modelData.name + " · " + modelData.entries + " 条"
                                            elide: Text.ElideMiddle
                                            verticalAlignment: Text.AlignVCenter
                                        }
                                        Toggle {
                                            id: toggle
                                            objectName: "glossaryToggle_" + modelData.name
                                            label: modelData.name + " 启用"
                                            checked: modelData.enabled
                                            Accessible.name: modelData.name + " 启用"
                                            onToggled: root.glossaryFileToggled(modelData.name, checked)
                                        }
                                        GeminiPillButton {
                                            id: remove
                                            objectName: "glossaryDelete_" + modelData.name
                                            glyph: "trash"
                                            text: "删除"
                                            onClicked: root.glossaryFileDeleteRequested(modelData.name)
                                        }
                                    }
                                }
                            }
                        }
                    }
                }
                AboutHero {
                    id: aboutHero
                    objectName: "aboutHero"
                    version: root.version
                    query: root.query
                    selected: root.page === 6
                    inViewport: y + height + root.contentTop > scroll.contentY + g.caption
                        && y + root.contentTop < scroll.contentY + scroll.availableHeight
                    keywords: "关于 GridStruct-V2 复制版本号 Windows 便携版 隐私 离线截图 文档表格识别 贴图录屏 划词翻译"
                }
                Section {
                    category: 6
                    keywords: "关于 GridStruct-V2 应用更新 版本更新 检查更新 高级更新设置 更新源地址 HTTPS manifest.json Cloudflare"
                    GeminiRow {
                        id: updateRow
                        objectName: "updateRow"
                        title: "应用更新"
                        height: implicitHeight + (updateProgress.visible ? g.large : 0)
                        hint: root.updateInfo.message || ""
                        keywords: "当前版本 下载并更新 立即重启更新"
                        GeminiPillButton {
                            objectName: "update"
                            // Windows 按下时就会令地址框失焦，写入失败回填旧地址后，松开会误查旧源。
                            // 保留键盘导航，由 _update_action 在保存成功后再移交焦点。
                            focusPolicy: Qt.TabFocus
                            text: root.updateInfo.action || "检查更新"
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
                    Item {
                        id: advancedRow
                        objectName: "advancedRow"
                        readonly property string title: "高级更新设置"
                        readonly property string hint: !source.text.trim() ? "GitHub 更新源"
                            : source.text.trim() === root.defaultSource ? "默认更新源" : "自定义更新源"
                        readonly property string keywords: "展开 收起 更新源地址 自定义更新源"
                        readonly property bool matches: parent.filterText
                            ? [parent.groupText, title, hint, keywords].join(" ").toLowerCase().includes(parent.filterText)
                            : parent.activeGroup
                        visible: matches
                        width: parent.width
                        readonly property real inset: width < 2 * g.comboMin ? g.medium : g.inset
                        readonly property real available: width - 2 * inset
                        implicitHeight: Math.max(g.rowHeight, advancedCopy.implicitHeight + g.rowPadding * 2)

                        Rectangle {
                            visible: advancedRow.y > 0
                            x: advancedRow.inset
                            width: advancedRow.available
                            height: 1
                            color: g.line
                        }
                        AbstractButton {
                            id: advanced
                            objectName: "advanced"
                            anchors.fill: parent
                            hoverEnabled: true
                            Accessible.name: (root.sourceError ? "修改" : root.advancedOpen ? "收起" : "展开") + advancedRow.title
                            Keys.onReturnPressed: clicked()
                            Keys.onEnterPressed: clicked()
                            onClicked: {
                                if (root.sourceError)
                                    source.forceActiveFocus()
                                else
                                    root.advancedOpen = !root.advancedOpen
                            }
                            background: Rectangle {
                                anchors.fill: parent
                                anchors.margins: g.tiny
                                radius: g.navRadius
                                property real highlight: advanced.down ? 1.5 : advanced.hovered ? 1 : 0
                                Behavior on highlight { NumberAnimation { duration: g.duration; easing.type: Easing.OutCubic } }
                                color: highlight <= 1
                                    ? Qt.tint(g.card, Qt.alpha(g.hover, highlight))
                                    : Qt.tint(g.hover, Qt.alpha(g.selected, highlight - 1))
                            }
                            contentItem: Item {
                                Column {
                                    id: advancedCopy
                                    x: advancedRow.inset
                                    anchors.verticalCenter: parent.verticalCenter
                                    width: Math.max(0, advancedTrailing.x - x - g.medium)
                                    spacing: g.tiny
                                    GeminiText { text: advancedRow.title; width: parent.width }
                                    GeminiText { text: advancedRow.hint; note: true; width: parent.width }
                                }
                                Row {
                                    id: advancedTrailing
                                    anchors.right: parent.right
                                    anchors.rightMargin: advancedRow.inset
                                    anchors.verticalCenter: parent.verticalCenter
                                    spacing: g.small
                                    GeminiText {
                                        visible: !!root.sourceError
                                        anchors.verticalCenter: parent.verticalCenter
                                        text: "需修改"
                                        note: true
                                        color: g.error
                                    }
                                    Rectangle {
                                        width: g.iconSize + g.medium
                                        height: width
                                        radius: width / 2
                                        anchors.verticalCenter: parent.verticalCenter
                                        property real activeLevel: advanced.hovered || root.advancedOpen ? 1 : 0
                                        Behavior on activeLevel { NumberAnimation { duration: g.duration; easing.type: Easing.OutCubic } }
                                        color: Qt.alpha(g.selected, activeLevel * (g.mode === "dark" ? 0.55 : 0.45))
                                        GeminiIcon {
                                            objectName: "advancedChevron"
                                            anchors.centerIn: parent
                                            width: g.iconSize + 2
                                            height: g.iconSize + 2
                                            name: "chevron-down"
                                            role: advanced.hovered || root.advancedOpen ? "text" : "note"
                                            rotation: root.advancedOpen ? 180 : 0
                                            Behavior on rotation { NumberAnimation { duration: g.duration; easing.type: Easing.OutCubic } }
                                        }
                                    }
                                }
                            }
                            GeminiFocus { radius: g.navRadius + g.ring; anchors.margins: g.ring }
                        }
                    }
                    Item {
                        id: sourceDisclosure
                        readonly property string filterText: parent.filterText
                        readonly property string groupText: parent.groupText
                        readonly property bool activeGroup: parent.activeGroup
                        readonly property bool matches: sourceRow.matches
                        visible: matches && (root.advancedOpen || height > 0)
                        width: parent.width
                        height: root.advancedOpen && matches ? sourceRow.implicitHeight : 0
                        clip: height < sourceRow.implicitHeight
                        Behavior on height { NumberAnimation { duration: g.duration; easing.type: Easing.OutCubic } }
                        Rectangle {
                            visible: root.advancedOpen
                            x: sourceRow.inset
                            width: sourceRow.available
                            height: 1
                            color: g.line
                            opacity: 0.65
                        }
                        GeminiRow {
                            id: sourceRow
                            visible: matches && root.advancedOpen
                            opacity: root.advancedOpen ? 1 : 0
                            Behavior on opacity { NumberAnimation { duration: g.duration; easing.type: Easing.OutCubic } }
                            title: "更新源地址"
                            hint: root.sourceError || "填写 HTTPS 清单地址。清空或连接失败时使用 GitHub。"
                            stacked: true
                            TextField {
                                id: source
                                objectName: "updateSource"
                                onTextChanged: root.sourceError = ""
                                Accessible.name: sourceRow.title
                                placeholderText: "留空使用 GitHub，或填写 HTTPS 清单地址"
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
                            GeminiPillButton {
                                objectName: "restoreSource"
                                text: "恢复默认"
                                enabled: source.text !== root.defaultSource
                                onClicked: {
                                    source.text = root.defaultSource
                                    source.editingFinished()
                                }
                            }
                        }
                    }
                }
                Section {
                    category: 6
                    GeminiRow {
                        title: "帮助"
                        keywords: "使用说明 打开数据目录 user-data"
                        GeminiPillButton { objectName: "help"; text: "使用说明" }
                        GeminiPillButton { objectName: "dataFolder"; text: "打开数据目录" }
                    }
                    GeminiRow {
                        objectName: "feedbackRow"
                        title: "反馈"
                        stacked: root.feedback && available < 2 * g.comboMin
                        keywords: "反馈问题 复制反馈模板 打开 Teams"
                        hint: root.feedback ? "打开 Teams 并复制模板，由你编辑后发送。" : ""
                        GeminiPillButton { objectName: "teams"; text: "反馈问题"; visible: root.feedback }
                        GeminiPillButton { objectName: "copy"; text: "复制反馈模板"; visible: !root.feedback }
                    }
                }
                Flow {
                    visible: root.query ? "关于 开发者 由 clay bai 开发 github 项目 开源许可 mit 第三方许可".includes(root.query) : root.page === 6
                    x: g.medium
                    width: parent.width - 2 * x
                    spacing: g.large
                    Row {
                        spacing: g.tiny
                        GeminiText { text: "由"; note: true }
                        FooterLink { objectName: "maintainer"; text: "Clay Bai" }
                        GeminiText { text: "开发"; note: true }
                    }
                    FooterLink { objectName: "project"; text: "GitHub 项目" }
                    FooterLink { objectName: "license"; text: "开源许可" }
                    FooterLink { objectName: "notices"; text: "第三方许可" }
                }
            }
        }
        // 让内容滚到标题背后。上方保持不透明，窗口按钮与页名下方都不透字。
        Rectangle {
            objectName: "fade"
            topRightRadius: g.cardRadius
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
}
