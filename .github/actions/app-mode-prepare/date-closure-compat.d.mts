import type { getDayOfWeek } from '@internationalized/date'

declare module '@internationalized/date' {
  export type DayOfWeek = NonNullable<Parameters<typeof getDayOfWeek>[2]>
}
