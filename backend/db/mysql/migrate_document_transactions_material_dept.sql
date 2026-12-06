# Run once on an existing document_transactions table.
# Splits stored 'Group::Dept' values into material_group and material_dept.
ALTER TABLE document_transactions
    ADD COLUMN material_dept VARCHAR(255) NULL AFTER material_group;

# material_dept is assigned first because MySQL applies SET assignments left to right.
UPDATE document_transactions
SET material_dept = NULLIF(TRIM(SUBSTRING(material_group, LOCATE('::', material_group) + 2)), ''),
    material_group = TRIM(SUBSTRING_INDEX(material_group, '::', 1))
WHERE LOCATE('::', material_group) > 0;
