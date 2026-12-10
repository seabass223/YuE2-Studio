import type React from "react"

import {
  ContextMenuItem,
  ContextMenuSeparator,
  ContextMenuSub,
  ContextMenuSubContent,
  ContextMenuSubTrigger,
} from "@/components/ui/context-menu"
import {
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuSub,
  DropdownMenuSubContent,
  DropdownMenuSubTrigger,
} from "@/components/ui/dropdown-menu"

export interface ItemProps {
  onSelect?: (event: Event) => void
  disabled?: boolean
  variant?: "default" | "destructive"
  asChild?: boolean
  className?: string
  title?: string
  children?: React.ReactNode
}

/** The same items render in a dropdown (⋮) or a right-click menu. */
export interface MenuKit {
  Item: React.ComponentType<ItemProps>
  Separator: React.ComponentType<{ className?: string }>
  Sub: React.ComponentType<{ children?: React.ReactNode }>
  SubTrigger: React.ComponentType<{ children?: React.ReactNode; className?: string }>
  SubContent: React.ComponentType<{ children?: React.ReactNode; className?: string }>
}

export const DROPDOWN: MenuKit = {
  Item: DropdownMenuItem,
  Separator: DropdownMenuSeparator,
  Sub: DropdownMenuSub,
  SubTrigger: DropdownMenuSubTrigger,
  SubContent: DropdownMenuSubContent,
}

export const CONTEXT: MenuKit = {
  Item: ContextMenuItem,
  Separator: ContextMenuSeparator,
  Sub: ContextMenuSub,
  SubTrigger: ContextMenuSubTrigger,
  SubContent: ContextMenuSubContent,
}

