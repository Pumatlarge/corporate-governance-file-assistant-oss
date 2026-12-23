import { useEffect } from 'react'
import { EditorContent, useEditor } from '@tiptap/react'
import StarterKit from '@tiptap/starter-kit'
import { Table } from '@tiptap/extension-table'
import { TableRow } from '@tiptap/extension-table-row'
import { TableHeader } from '@tiptap/extension-table-header'
import { TableCell } from '@tiptap/extension-table-cell'

interface Props {
  value: Record<string, unknown>
  onChange: (value: Record<string, unknown>) => void
}

export default function RichTextEditor({ value, onChange }: Props) {
  const editor = useEditor({
    extensions: [
      StarterKit.configure({ bold: false }),
      Table.configure({ resizable: false }),
      TableRow,
      TableHeader,
      TableCell,
    ],
    content: value,
    editorProps: {
      attributes: { class: 'proposal-editor' },
      transformPastedHTML(html: string) {
        return html
          .replace(/<(img|svg|canvas|iframe)[^>]*>.*?<\/\1>/gis, '')
          .replace(/<(img|svg|canvas|iframe)[^>]*\/?>/gis, '')
          .replace(/<\/?(strong|b)(\s[^>]*)?>/gi, '')
          .replace(/\s(style|class|id)="[^"]*"/gi, '')
      },
    },
    onUpdate: ({ editor: current }: { editor: { getJSON: () => Record<string, unknown> } }) => onChange(current.getJSON()),
  })

  useEffect(() => {
    if (editor && JSON.stringify(editor.getJSON()) !== JSON.stringify(value)) {
      editor.commands.setContent(value)
    }
  }, [editor, value])

  if (!editor) return null

  return (
    <div className="editor-shell">
      <div className="editor-toolbar">
        <button type="button" onClick={() => editor.chain().focus().toggleBulletList().run()} className={editor.isActive('bulletList') ? 'active' : ''}>项目符号</button>
        <button type="button" onClick={() => editor.chain().focus().toggleOrderedList().run()} className={editor.isActive('orderedList') ? 'active' : ''}>编号</button>
        <button type="button" onClick={() => editor.chain().focus().insertTable({ rows: 3, cols: 3, withHeaderRow: true }).run()}>插入表格</button>
        <button type="button" onClick={() => editor.chain().focus().deleteTable().run()} disabled={!editor.can().deleteTable()}>删除表格</button>
      </div>
      <EditorContent editor={editor} />
      <p className="editor-hint">议案正文统一使用常规字重；从 Word 粘贴时仅保留段落、列表和简单表格，图片及浮动对象会被移除。</p>
    </div>
  )
}
