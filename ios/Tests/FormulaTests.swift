import SwiftUI
import XCTest
@testable import HerdrLink

final class FormulaTests: XCTestCase {
    private func formulas(_ source: String) -> [String] {
        Markdown.parse(source).flatMap { block -> [String] in
            func of(_ text: AttributedString) -> [String] { text.runs[FormulaAttribute.self].compactMap { formula, _ in formula.map { ($0.isDisplay ? "D " : "") + $0.source } } }
            switch block.kind {
            case .formula(let formula): return ["B " + formula.source]
            case .paragraph(let text), .heading(_, let text), .quote(let text): return of(text)
            case .list(let items): return items.flatMap { of($0.text) }
            case .table(let header, let rows): return ([header] + rows).flatMap { $0.flatMap(of) }
            case .code, .draft, .rule: return []
            }
        }
    }

    private func letters(_ source: String) -> String {
        guard case .paragraph(let text)? = Markdown.parse(source).first?.kind else { return "" }
        return String(text.characters)
    }

    /// The answer in which it was seen that there were no formulas: signs, half of it slanted.
    func testAnAnswerAboutTraining() throws {
        let source = #"""
        在 PPO 或 GRPO 里，每个 Token $t$ 都有一个新旧策略的概率比（重要性采样比）：
        $$r_t(\theta) = \frac{\pi_\theta(o_t \mid q, o_{<t})}{\pi_{\text{old}}(o_t \mid q, o_{<t})}$$

        传统 PPO/GRPO 的损失函数是把 $r_t(\theta)$ 放进 `min-clip` 里直接对整体求导：
        $$L_{\text{PPO/GRPO}} = -\min\Big(r_t(\theta)A_t,\ \text{clip}(r_t(\theta), 1-\epsilon, 1+\epsilon)A_t\Big)$$
        - **致命缺陷**：一旦概率比 $r_t(\theta)$ 飘出了 $[1-\epsilon, 1+\epsilon]$ 边界，参数 $\theta$ 的导数变成 **0**。
        """#
        let blocks = Markdown.parse(source)
        XCTAssertEqual(blocks.count, 5)
        guard case .paragraph(let first) = blocks[0].kind, case .formula(let ratio) = blocks[1].kind, case .formula(let loss) = blocks[3].kind, case .list(let items) = blocks[4].kind else { return XCTFail("\(blocks)") }
        XCTAssertEqual(String(first.characters), "在 PPO 或 GRPO 里，每个 Token t 都有一个新旧策略的概率比（重要性采样比）：")
        XCTAssertTrue(ratio.source.hasPrefix(#"r_t(\theta) = \frac"#) && ratio.isDisplay)
        XCTAssertEqual(ratio.words, "rₜ(θ) = (π_θ(oₜ | q, o_(<t)))/(π_(old)(oₜ | q, o_(<t)))")
        XCTAssertEqual(String(items[0].text.characters), "致命缺陷：一旦概率比 rₜ(θ) 飘出了 [1-ε, 1+ε] 边界，参数 θ 的导数变成 0。")
        XCTAssertFalse(items[0].text.runs.contains { $0.inlinePresentationIntent?.contains(.emphasized) == true })
        for formula in [ratio, loss] { XCTAssertNotNil(FormulaPicture.of(formula, size: 17), formula.source) }
        XCTAssertGreaterThan(try XCTUnwrap(FormulaPicture.of(loss, size: 17)).pieces.count, 2)
    }

    func testTheSignsOfAFormula() {
        XCTAssertEqual(formulas(#"设$x$为 \(y^2\)，$O(n \log n)$、$|x|$、$[0,1]$、$5$、$50\%$、$`a_b`$ 与 $ \theta $"#), ["x", "y^2", #"O(n \log n)"#, "|x|", "[0,1]", "5", #"50\%"#, "a_b", #"\theta"#])
        XCTAssertEqual(formulas("甲 $$x=1$$ 乙"), ["D x=1"])
        XCTAssertEqual(formulas("$$\nx = 1\n\n+ 2\n$$\n后"), ["B x = 1\n\n+ 2"])
        XCTAssertEqual(formulas("\\[\nx = 1\n\\]"), ["B x = 1"])
        XCTAssertEqual(formulas("前\n\\[ E = mc^2 \\]，\n后"), ["B E = mc^2"])
        XCTAssertEqual(formulas("\\begin{align*}\na &= b \\\\\nc &= d\n\\end{align*}"), ["B \\begin{align*}\na &= b \\\\\nc &= d\n\\end{align*}"])
        XCTAssertEqual(formulas("> 引用 $x_1$"), ["x_1"])
        XCTAssertEqual(formulas("# 标题 $x_1$"), ["x_1"])
        XCTAssertEqual(formulas("- 目标：$$x^2$$\n- 其他"), ["D x^2"])
        XCTAssertEqual(formulas("| 名 | 式 |\n|---|---|\n| 条件概率 | $P(A|B)$ |"), ["P(A|B)"])
        XCTAssertEqual(formulas(#"$\text{if $x>0$ then}$"#), [#"\text{if $x>0$ then}"#])
    }

    /// Prices, names of a shell and brackets that were only escaped stay what they are.
    func testOtherThingsWithTheSameSigns() {
        for source in ["价格从 $5 涨到 $10，再到 $20", "It costs $5 per month or 10$ per year", "US$5 和 HK$10，$5-$10，$5/$10，$5 (US$)", "$HOME/bin:$PATH 和 ${A}/${B} 还有 $A=$B",
                       "echo $A $B; export X=$Y_$Z", "$.ui.log / $.ui.status", "正则 ^foo$ 与 ^bar$ 以及 $1,000 到 $2,000", "$$ 是进程号，$$ 也是", "awk '{print $1}' | sort $2",
                       "成本 $5，合计 20$。", "没有结尾 $x", "$ ls $"] {
            XCTAssertEqual(formulas(source), [], source)
            XCTAssertEqual(letters(source), source)
        }
        XCTAssertEqual(letters(#"引用 \[1\] 和 \[甲\]，\$5，\(没有结尾"#), "引用 [1] 和 [甲]，$5，(没有结尾")
        XCTAssertEqual(formulas("```\n$$\nx\n$$\n```\n`$x$`"), [])
        // Before its end has come it is a paragraph, and so is everything behind it.
        XCTAssertEqual(Markdown.parse("$$\nx = 1\n\n- 甲").count, 2)
        XCTAssertEqual(Markdown.parse(#"$x$ 和 $y_1$"#, formulas: false).count, 1)
        XCTAssertEqual(formulas(#"$x$ $$y$$"#).count, 2)
    }

    func testAListShowsAFormulaInLetters() {
        XCTAssertEqual(RowText.answer("\n**结论**：$r_t(\\theta)$ 超过 \\(1+\\epsilon\\)，花了 $5，用 `$x$`"), "结论：rₜ(θ) 超过 1+ε，花了 $5，用 $x$")
        XCTAssertEqual(RowText.answer("$$\nx^2 = 1\n$$\n后"), "x² = 1")
        XCTAssertEqual(CrewWords.firstLine("$\\alpha$ 是 0.1"), "α 是 0.1")
        XCTAssertEqual(RowText.flat("echo $A_1$"), "echo $A_1$")
    }

    func testTheWayAFormulaIsSaid() {
        for (source, words) in [(#"\frac{a+b}{2}"#, "(a+b)/2"), (#"\sqrt[3]{x}"#, "³√x"), (#"\mathbb{E}_{x\sim p}[f(x)]"#, "E_(x∼ p)[f(x)]"), (#"x^{2} + y_{10}"#, "x² + y₁₀"), (#"\log_2 8"#, "log₂ 8"),
                                (#"\text{Reward}_{\text{total}}"#, "Rewardₜₒₜₐₗ"), (#"\hat y \le \bar{x}"#, "y ≤ x"), (#"\begin{cases} 1 & x>0 \\ 0 \end{cases}"#, "1 x>0 0"), ("", ""), (#"\"#, "")] {
            XCTAssertEqual(Formula(source: source, isDisplay: false).words, words, source)
        }
    }

    /// What language models write, in commands that the library does not have as well.
    func testFormulasThatHaveToBeDrawn() {
        for source in [#"E = mc^2 \tag{1}"#, #"\left(\frac{a}{b} \middle| c \right)"#, #"\begin{array}{c|cc} a & b \\ \hline c & d \end{array}"#, #"\mathop{\arg\max}\limits_{a} Q(s,a)"#, #"\mathds{1}[x>0]"#,
                       #"a \triangleq b \coloneqq c"#, #"\text{loss_fn} + 50%"#, #"\notknown{x} + y"#, #"\hat{A}_t^{\text{GAE}(\gamma,\lambda)} = \sum_{l=0}^{\infty} (\gamma\lambda)^l \delta_{t+l}"#,
                       #"\begin{aligned} a &= b \\ &= c \end{aligned}"#, #"\text{损失} = \lambda \cdot \text{熵}"#, #"\prescript{14}{6}{C} \phantom{x} \hspace{1em} y"#, #"\argmax_x f(x), \dotsc, z"#, #"\operatorname*{argmin}_\theta \|x\|_2^2"#] {
            XCTAssertNotNil(FormulaPicture.of(Formula(source: source, isDisplay: true), size: 17), source)
        }
        for source in [#"\frac{a}{"#, #"\left( x"#, "", #"\begin{nothing} x \end{nothing}"#] { XCTAssertNil(FormulaPicture.of(Formula(source: source, isDisplay: true), size: 17), source) }
        // Depth has an end, or it would be the end of the app.
        let deep = String(repeating: "{", count: 1_500) + "x" + String(repeating: "}", count: 1_500)
        XCTAssertNil(Formula.made(Array(deep.utf8)[...], isDisplay: true, isSure: true))
        XCTAssertFalse(Formula(source: deep, isDisplay: true).words.isEmpty)
    }

    func testWhereALongFormulaBreaks() {
        func plan(_ widths: [CGFloat], _ width: CGFloat, _ inside: [Bool]? = nil) -> FormulaLines.Plan { FormulaLines.plan(widths, inside: inside ?? widths.map { _ in false }, width: width, indent: 20) }
        XCTAssertEqual(plan([100, 100], 220), .init(scale: 1, rows: [0..<2]))
        XCTAssertEqual(plan([110, 110], 200), .init(scale: 200.0 / 220, rows: [0..<2]))
        XCTAssertEqual(plan([150, 150, 150], 320), .init(scale: 1, rows: [0..<2, 2..<3]))
        // Within brackets only when there is no other way.
        XCTAssertEqual(plan([150, 100, 100, 100], 320, [false, true, false, false]).rows, [0..<1, 1..<4])
        XCTAssertEqual(plan([50, 200, 200], 300, [false, true, false]).rows, [0..<2, 2..<3])
        XCTAssertEqual(plan([400, 100], 300).scale, 0.75)
        XCTAssertEqual(plan([1_000], 300), .init(scale: FormulaLines.smallest, rows: [0..<1]))
    }

    /// Many signs without an end must not be looked for again and again.
    func testManyOpenSignsAreReadQuickly() {
        for piece in ["$$ a\n", "$a {", "\\( a ", "\\[ a\n", "\\begin{align} a\n", "$$\n\n", "$\\{"] {
            let source = String(repeating: piece, count: 64_000 / piece.utf8.count), start = Date()
            _ = Markdown.parse(source)
            XCTAssertLessThan(Date().timeIntervalSince(start), 1.5, piece)
        }
    }

    /// A plan is decided on as it was written.
    func testAPlanKeepsEverySign() {
        let source = "# 计划\n\n把 $x$ 改成 $y$。"
        XCTAssertTrue(PlanPage.isExact(source))
        XCTAssertEqual(MarkdownPages.page(source, exact: true).blocks.count, 2)
    }
}
