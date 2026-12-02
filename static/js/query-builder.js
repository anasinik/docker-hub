// Query builder for the log query language (docs/log-query-syntax.md).
//
// The builder keeps a tree of groups and conditions, draws it as form controls and
// writes it as query text into the "q" field, which is what the server parses:
//
//   group (ALL = AND / ANY = OR, optionally NOT)
//   ├── condition: field, operator, value     ->  level:ERROR
//   └── group                                  ->  ( ... ) in the query text
//
// After a search the server sends the parsed query back as a tree (query-builder-tree),
// so the builder shows the same query again.
//
// Values typed by the user are only ever set with .value / .textContent, never as HTML.

(function () {
    "use strict";

    const container = document.getElementById("query-builder");
    if (!container) {
        return;
    }
    const queryField = document.getElementById(container.dataset.queryField);
    const notice = document.querySelector(".query-builder-notice");
    const fields = JSON.parse(document.getElementById("query-builder-fields").textContent);
    const treeElement = document.getElementById("query-builder-tree");

    const fieldsByName = new Map(fields.map((field) => [field.name, field]));
    const KEYWORDS = new Set(["AND", "OR", "NOT"]);
    // a value without these characters (and not a keyword) needs no quotes
    const PLAIN_VALUE = /^[^\s()":<>=\\]+$/;

    // model

    function newCondition() {
        const field = fields[0];
        return { kind: "condition", field: field.name, operator: field.operators[0].value, value: defaultValue(field) };
    }

    function newGroup() {
        return { kind: "group", match: "AND", negated: false, children: [newCondition()] };
    }

    function defaultValue(field) {
        return field.input === "select" ? field.choices[0] : "";
    }

    // tree from the server -> model

    function groupFromTree(node) {
        switch (node.type) {
            case "and":
            case "or":
                return {
                    kind: "group",
                    match: node.type.toUpperCase(),
                    negated: false,
                    children: node.operands.map(itemFromTree),
                };
            case "not": {
                const operand = node.operand;
                if (operand.type === "and" || operand.type === "or") {
                    // NOT (a OR b) is one negated group
                    return Object.assign(groupFromTree(operand), { negated: true });
                }
                return { kind: "group", match: "AND", negated: true, children: [itemFromTree(operand)] };
            }
            default:
                return { kind: "group", match: "AND", negated: false, children: [itemFromTree(node)] };
        }
    }

    function itemFromTree(node) {
        return node.type === "condition" ? conditionFromTree(node) : groupFromTree(node);
    }

    function conditionFromTree(node) {
        const field = fieldsByName.get(node.field.toLowerCase());
        let operator = node.operator;
        let value = node.value;
        if (field.input === "select") {
            value = value.toUpperCase();
        } else if (field.input === "datetime") {
            [operator, value] = datetimeFromQuery(operator, value);
        }
        return { kind: "condition", field: field.name, operator: operator, value: value };
    }

    function datetimeFromQuery(operator, value) {
        // the query allows "2027-01-10 08:00" and a date alone, the input needs "2027-01-10T08:00"
        value = value.trim().replace(" ", "T");
        if (value.includes("T")) {
            return [operator, value];
        }
        // a date alone means the whole day: "until 10th" = "before the 11th starts"
        if (operator === "<=" || operator === ">") {
            const next = new Date(value + "T00:00:00Z");
            next.setUTCDate(next.getUTCDate() + 1);
            return [operator === "<=" ? "<" : ">=", next.toISOString().slice(0, 10) + "T00:00"];
        }
        return [operator, value + "T00:00"];
    }

    // model -> query text

    function formatValue(value) {
        if (PLAIN_VALUE.test(value) && !KEYWORDS.has(value.toUpperCase())) {
            return value;
        }
        return '"' + value.replace(/\\/g, "\\\\").replace(/"/g, '\\"') + '"';
    }

    function conditionText(condition) {
        const value = condition.value.trim();
        if (!value) {
            return ""; // conditions without a value are left out
        }
        return condition.field + condition.operator + formatValue(value);
    }

    function groupParts(group) {
        return group.children
            .map((child) => (child.kind === "group" ? groupText(child) : conditionText(child)))
            .filter(Boolean);
    }

    // a group used inside another group
    function groupText(group) {
        const parts = groupParts(group);
        if (!parts.length) {
            return "";
        }
        const joined = parts.join(" " + group.match + " ");
        if (group.negated) {
            return "NOT (" + joined + ")";
        }
        return parts.length === 1 ? joined : "(" + joined + ")";
    }

    function queryText(root) {
        const parts = groupParts(root);
        const joined = parts.join(" " + root.match + " ");
        return root.negated && parts.length ? "NOT (" + joined + ")" : joined;
    }

    // drawing

    function element(tag, attributes, children) {
        const node = document.createElement(tag);
        Object.entries(attributes || {}).forEach(([name, value]) => {
            if (name === "text") {
                node.textContent = value;
            } else {
                node.setAttribute(name, value);
            }
        });
        (children || []).forEach((child) => node.append(child));
        return node;
    }

    function select(label, options, selected, onChange) {
        const control = element("select", { "aria-label": label });
        options.forEach(([value, text]) => {
            const option = element("option", { value: value, text: text });
            option.selected = value === selected;
            control.append(option);
        });
        control.addEventListener("change", () => onChange(control.value));
        return control;
    }

    function button(text, label, onClick, className) {
        const control = element("button", { type: "button", class: className || "query-builder-add", text: text });
        if (label) {
            control.setAttribute("aria-label", label);
        }
        control.addEventListener("click", onClick);
        return control;
    }

    function valueInput(field, condition) {
        if (field.input === "select") {
            return select(field.label + " value", field.choices.map((choice) => [choice, choice]), condition.value, (value) => {
                condition.value = value;
                changed(false);
            });
        }

        const types = { number: "number", datetime: "datetime-local", text: "text" };
        const input = element("input", { type: types[field.input], "aria-label": field.label + " value" });
        if (field.placeholder) {
            input.placeholder = field.placeholder;
        }
        if (field.input === "number") {
            input.min = field.min;
            input.max = field.max;
        }
        if (field.input === "datetime") {
            input.step = 1;
        }
        input.value = condition.value;
        // typing only changes the text, the builder is not drawn again (the input keeps focus)
        input.addEventListener("input", () => {
            condition.value = input.value;
            changed(false);
        });
        return input;
    }

    function drawCondition(condition, parent) {
        const field = fieldsByName.get(condition.field);

        const fieldSelect = select("Field", fields.map((f) => [f.name, f.label]), condition.field, (name) => {
            const newField = fieldsByName.get(name);
            condition.field = name;
            condition.operator = newField.operators[0].value;
            condition.value = defaultValue(newField);
            changed(true);
        });
        const operatorSelect = select(
            "Operator",
            field.operators.map((operator) => [operator.value, operator.label]),
            condition.operator,
            (operator) => {
                condition.operator = operator;
                changed(false);
            },
        );
        const remove = button("\u00d7", "Remove condition", () => {
            parent.children.splice(parent.children.indexOf(condition), 1);
            changed(true);
        }, "query-builder-remove");

        return element("div", { class: "query-builder-condition" }, [
            fieldSelect, operatorSelect, valueInput(field, condition), remove,
        ]);
    }

    function drawGroup(group, parent) {
        const matchSelect = select("Match", [["AND", "all"], ["OR", "any"]], group.match, (match) => {
            group.match = match;
            changed(false);
        });

        const negate = element("input", { type: "checkbox" });
        negate.checked = group.negated;
        negate.addEventListener("change", () => {
            group.negated = negate.checked;
            changed(true);
        });

        const header = element("div", { class: "query-builder-group-header" }, [
            element("span", { text: group.negated ? "Exclude logs that match" : "Match" }),
            matchSelect,
            element("span", { text: "of these conditions" }),
            element("label", { class: "query-builder-not" }, [negate, " NOT"]),
        ]);
        if (parent) {
            header.append(button("Remove group", null, () => {
                parent.children.splice(parent.children.indexOf(group), 1);
                changed(true);
            }, "query-builder-remove-group"));
        }

        const children = element("div", { class: "query-builder-children" });
        group.children.forEach((child) => {
            children.append(child.kind === "group" ? drawGroup(child, group) : drawCondition(child, group));
        });

        const actions = element("div", { class: "query-builder-actions" }, [
            button("+ Condition", null, () => {
                group.children.push(newCondition());
                changed(true);
            }),
            button("+ Group", null, () => {
                group.children.push(newGroup());
                changed(true);
            }),
        ]);

        const classes = "query-builder-group" + (group.negated ? " is-negated" : "");
        return element("div", { class: classes }, [header, children, actions]);
    }

    function draw() {
        container.replaceChildren(drawGroup(root, null));
    }

    // state

    function changed(redraw) {
        if (redraw) {
            draw();
        }
        queryField.value = queryText(root);
        notice.hidden = true;
    }

    let root;
    if (treeElement) {
        // the query that was just searched
        root = groupFromTree(JSON.parse(treeElement.textContent));
    } else {
        root = newGroup();
        // an invalid query stays in the field until the builder is changed
        notice.hidden = !queryField.value.trim();
    }

    queryField.addEventListener("input", () => {
        notice.hidden = false;
    });

    draw();
    container.hidden = false;
})();
