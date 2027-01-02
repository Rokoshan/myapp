export const orderFromLabels: Record<string, string> = {
  ck: 'CK (ครัวกลาง)', store: 'Store', market: 'Market', weekly: 'Weekly', supplier: 'Supplier',
  unresolved: 'ยังไม่ระบุแหล่งสั่ง', none: 'ไม่มีใน Order From',
}
export const orderFromColors: Record<string, string> = {
  ck: 'blue', store: 'cyan', market: 'green', weekly: 'purple', supplier: 'orange', unresolved: 'gold', none: 'default',
}
export const orderFromOrder = Object.keys(orderFromLabels)
