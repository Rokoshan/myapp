# Run once on an existing ending_template table.
# Keeps one template per month: the same material may appear in different months.
ALTER TABLE ending_template
    DROP PRIMARY KEY,
    ADD PRIMARY KEY (template_date, department_template, material_code);
