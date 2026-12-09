// Export page (export.html.py, which writes this script into the page): shortcuts of the period, and the size of
// the file, refused beyond what Excel opens (as export.csv.py). The form works without it.
(function () {
    "use strict";
    const PAGE = window.susanooExport;
    const form = document.getElementById("export");
    if (!PAGE || !form) {
        return;
    }
    const boxes = Array.from(form.querySelectorAll("input[name=sensor]"));
    const from = form.elements.from;
    const to = form.elements.to;
    const step = form.elements.step;
    const minmax = form.elements.minmax;
    const format = form.elements.format;
    const estimate = document.getElementById("estimate");
    // Measures read beyond which the visitor is told that the file may take minutes: the NAS reads ~100 000 a second
    // (its 21 million measures of 2020 to 2026, duplicates included, in 3 minutes), a Raspberry Pi fewer
    const MANY_MEASURES = 2000000;
    // An Excel file is compressed: from a fifth (to the minute) to half (daily) of the CSV file's size
    const EXCEL_SIZE = 0.25;
    const download = form.querySelector("button[type=submit]");

    // The text {fields} replaced (as i18n.fill())
    function fill(text, fields) {
        return String(text).replace(/\{(\w+)\}/g, (all, name) => (name in fields ? String(fields[name]) : all));
    }

    function pad(number) {
        return String(number).padStart(2, "0");
    }

    // A local date written "YYYY-MM-DD" (the date inputs' values), and the local midnight starting it
    function dateText(date) {
        return date.getFullYear() + "-" + pad(date.getMonth() + 1) + "-" + pad(date.getDate());
    }

    function midnight(text, daysAfter) {
        const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(text || "");
        return match ? new Date(Number(match[1]), Number(match[2]) - 1, Number(match[3]) + (daysAfter || 0)) : null;
    }

    function number(value) {
        return value.toLocaleString(PAGE.language);
    }

    function size(bytes) {
        return bytes < 1e6 ? fill(PAGE.texts.size_kb, {size: number(Math.max(1, Math.round(bytes / 1e3)))})
            : fill(PAGE.texts.size_mb, {size: number(Math.round(bytes / 1e5) / 10)});
    }

    function chosen() {
        return boxes.filter((box) => box.checked);
    }

    function update() {
        minmax.disabled = step.value === "60";  // to the minute: the measures themselves
        const sensors = chosen();
        const start = midnight(from.value);
        const end = midnight(to.value, 1);
        let message;
        let valid = false;
        if (!sensors.length) {
            message = PAGE.texts.no_sensor;
        } else if (!start || !end || start >= end) {
            message = PAGE.texts.bad_period;
        } else {
            // As csv_export.estimated_rows(): a line per bucket, or per measure of the most frequent sensor; none
            // before the first measure nor after the last one (to the day)
            const intervals = sensors.map((box) => Math.max(Number(step.value), Number(box.dataset.interval)));
            const finest = Math.min(...intervals);
            const first = Math.max(start, Math.min(...sensors.map((box) => midnight(box.dataset.first))));
            const last = Math.min(end, Math.max(...sensors.map((box) => midnight(box.dataset.last, 1))));
            const rows = Math.max(0, Math.ceil((last - first) / 1000 / finest));
            // About 18 characters for the date, 6 a value and 1 a separator; a sensor measured less often than the
            // lines leaves most of its cells empty (every 15 min: 1 line in 15 to the minute). One column even with
            // the min and max: directions, running totals (data-single)
            let columns = 1;
            let width = 18;
            sensors.forEach((box, index) => {
                const count = minmax.checked && !minmax.disabled && !box.dataset.single ? 3 : 1;
                columns += count;
                width += count * (1 + 6 * finest / intervals[index]);
            });
            valid = rows <= PAGE.maxRows;
            const excel = format && format.value === "xlsx";
            message = fill(valid ? PAGE.texts.estimate : PAGE.texts.too_many_rows, {
                rows: number(rows), columns: number(columns), size: size(rows * width * (excel ? EXCEL_SIZE : 1)),
                max: number(PAGE.maxRows),
            });
            // Measures read: each sensor's over its part of the period
            let measures = 0;
            for (const box of sensors) {
                const measured = Math.min(end, midnight(box.dataset.last, 1)) -
                    Math.max(start, midnight(box.dataset.first));
                measures += Math.max(0, measured / 1000 / Number(box.dataset.interval));
            }
            if (valid && measures > MANY_MEASURES) {
                message += " " + fill(PAGE.texts.slow, {measures: number(Math.round(measures / 1e5) * 1e5)});
            }
        }
        estimate.textContent = message;
        estimate.classList.toggle("error", !valid);
        download.disabled = !valid;
    }

    form.addEventListener("click", (event) => {
        const button = event.target.closest("button[data-days], button[data-check]");
        if (!button) {
            return;
        }
        if (button.dataset.check) {
            for (const box of boxes) {
                box.checked = button.dataset.check === "all";
            }
        } else if (button.dataset.days === "all") {
            // From the first measure of the sensors chosen
            const firsts = chosen().map((box) => box.dataset.first).sort();
            from.value = firsts[0] || from.min;
            to.value = PAGE.today;
        } else {
            const today = midnight(PAGE.today);
            from.value = dateText(new Date(today.getFullYear(), today.getMonth(),
                today.getDate() - Number(button.dataset.days) + 1));
            // Not before the first measure: the browser would refuse to send the form (the input's min)
            if (from.value < from.min) {
                from.value = from.min;
            }
            to.value = PAGE.today;
        }
        update();
    });
    form.addEventListener("input", update);
    form.addEventListener("change", update);
    update();
})();
