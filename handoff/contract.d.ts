/** JSON exchanged by the business layer. Never send provider credentials to the browser. */
export interface TableTask {
  prompt_description: string
  field_list: Record<string, string>
  field_types?: Record<string, {kind: "text" | "numeric" | "mixed" | "unknown"}>
  examples?: {
    text: string
    extractions: {
      field: string
      value: string
      entity?: string | null
      unit?: string | null
      conditions?: string | null
      quote: string
      quotes?: Partial<Record<"entity" | "value" | "unit" | "conditions", string>>
    }[]
  }[]
}

/** Zero-based Unicode code points in the exact input string. End is exclusive. */
export interface SourceSpan {
  start: number
  end: number
  quote: string
}

export interface DraftRow {
  id: string
  /** An explicitly paired measurement that survives in the same table. */
  measurement_id?: string
  field: string
  cells: Record<string, string | null>
  subject: string | null
  unit: string | null
  conditions: string | null
  occasion: string | null
  scope: string | null
  review: "pending"
  value_span: SourceSpan
  evidence: (SourceSpan & {
    roles: string[]
    table?: string
    row?: number
    column?: number
  })[]
}

export interface TableResult {
  schema_version: "1"
  engine_version: string
  mode: "live" | "replay"
  status: "needs_review" | "partial"
  source_sha256: string
  calls: number
  columns: string[]
  rows: DraftRow[]
  review: {
    required: true
    first_read: string
    problems: {chunk: string, code: string}[]
    uncertain_chunks: number
    table_fallbacks: number
    withheld_first_read: number
  }
}
