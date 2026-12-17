// Icon helpers.
// - <NamedIcon name="calendar-days"/>: renders a lucide icon from its kebab-case name (widgets and
//   extensions declare icons by name). Only the curated set below is bundled (no 1 600-chunk build);
//   unknown names fall back to a puzzle piece. Add names here when needed.
// - <Avatar label="Acme"/>: initials avatar with a stable hue per label.
import * as React from 'react'
import {
  Activity, AlarmClock, Archive, BarChart3, Bell, Bot, Brain, Briefcase, Calendar, CalendarClock, CalendarDays, ChartLine, ChartPie,
  CheckCircle2, CircleDollarSign, Clock, Cloud, Code2, Coins, Cpu, Database, DollarSign, Download, Euro, Eye, File,
  FileText, Flag, Folder, Gauge, GitBranch, Globe, Hammer, HardDrive, Heart, Home, Inbox, Key, Layers,
  LayoutDashboard, LayoutGrid, Link, List, ListChecks, Lock, Mail, Map, MemoryStick, MessageSquare, MessagesSquare,
  Mic, Monitor, Moon, Network, Newspaper, Package, PenLine, Puzzle, Receipt, Rocket, Rss, Search, Send, Server,
  Settings, Shield, ShoppingBag, ShoppingCart, Sparkles, Star, Store, Sun, Tag, Target, Terminal, Timer, TrendingUp,
  Trophy, Truck, Upload, User, Users, Wallet, Wifi, Wrench, Zap, DatabaseBackup, Radar, NotebookPen, TriangleAlert,
  BookOpen, CloudUpload, ChartColumn, Notebook, Bug, Image, Video, Music, Handshake, Clapperboard, GraduationCap, FolderPlus,
  CreditCard, AppWindow, ArrowRight, ExternalLink, Info, Plus, Check, X, Pencil, Trash, Funnel, RefreshCw, Phone, MapPin,
  Building, MessageCircle, Lightbulb, FilePlus, Contact, WandSparkles, Gamepad2, StickyNote, Loader, BellDot, History, Files, Radio, Play, Plug, Banknote,
  FolderOpen, UsersRound, Boxes, type LucideIcon,
} from 'lucide-react'
import { cn } from '@/lib/utils'

const ICONS: Record<string, LucideIcon> = {
  loader: Loader, 'bell-dot': BellDot, history: History, files: Files, radio: Radio, play: Play, plug: Plug, banknote: Banknote,
  activity: Activity, 'alarm-clock': AlarmClock, archive: Archive, 'bar-chart': BarChart3, 'bar-chart-3': BarChart3,
  bell: Bell, bot: Bot, brain: Brain, briefcase: Briefcase, calendar: Calendar, 'calendar-clock': CalendarClock, 'calendar-days': CalendarDays,
  'chart-line': ChartLine, 'chart-pie': ChartPie, 'check-circle': CheckCircle2, 'circle-dollar-sign': CircleDollarSign,
  clock: Clock, cloud: Cloud, code: Code2, coins: Coins, cpu: Cpu, database: Database, 'dollar-sign': DollarSign,
  download: Download, euro: Euro, eye: Eye, file: File, 'file-text': FileText, flag: Flag, folder: Folder, gauge: Gauge,
  'git-branch': GitBranch, globe: Globe, hammer: Hammer, 'hard-drive': HardDrive, heart: Heart,
  home: Home, inbox: Inbox, key: Key, layers: Layers, 'layout-dashboard': LayoutDashboard, 'layout-grid': LayoutGrid,
  link: Link, list: List, 'list-checks': ListChecks, lock: Lock, mail: Mail, map: Map, 'memory-stick': MemoryStick,
  'message-square': MessageSquare, 'messages-square': MessagesSquare, mic: Mic, monitor: Monitor, moon: Moon,
  network: Network, newspaper: Newspaper, package: Package, 'pen-line': PenLine, puzzle: Puzzle, receipt: Receipt,
  rocket: Rocket, rss: Rss, search: Search, send: Send, server: Server, settings: Settings, shield: Shield,
  'shopping-bag': ShoppingBag, 'shopping-cart': ShoppingCart, sparkles: Sparkles, star: Star, store: Store, sun: Sun,
  tag: Tag, target: Target, terminal: Terminal, timer: Timer, 'trending-up': TrendingUp, trophy: Trophy, truck: Truck,
  upload: Upload, user: User, users: Users, wallet: Wallet, wifi: Wifi, wrench: Wrench, zap: Zap,
  'database-backup': DatabaseBackup, radar: Radar, 'notebook-pen': NotebookPen, 'triangle-alert': TriangleAlert,
  'book-open': BookOpen, 'cloud-upload': CloudUpload, 'chart-column': ChartColumn, notebook: Notebook, bug: Bug,
  image: Image, video: Video, music: Music, handshake: Handshake, clapperboard: Clapperboard, 'graduation-cap': GraduationCap,
  'folder-plus': FolderPlus, 'credit-card': CreditCard, 'app-window': AppWindow, 'arrow-right': ArrowRight,
  'external-link': ExternalLink, info: Info, plus: Plus, check: Check, x: X, pencil: Pencil, trash: Trash, filter: Funnel,
  'refresh-cw': RefreshCw, phone: Phone, 'map-pin': MapPin, building: Building, 'message-circle': MessageCircle,
  lightbulb: Lightbulb, 'file-plus': FilePlus, contact: Contact, 'wand-sparkles': WandSparkles,
  'gamepad-2': Gamepad2, 'sticky-note': StickyNote, 'folder-open': FolderOpen, 'users-round': UsersRound, boxes: Boxes,
}

/** Every icon name NamedIcon knows (the icon picker of the Apps panel). */
export const ICON_NAMES = Object.keys(ICONS)

/** An emoji given as an icon (the Apps panel lets the user pick one instead of a named icon): pictographs, flags
 *  (two regional indicators) and keycaps (1️⃣, #️⃣). */
export const isEmojiIcon = (name?: string | null) =>
  !!name && !name.startsWith('data:') && !Object.hasOwn(ICONS, name.toLowerCase()) && /\p{Extended_Pictographic}|\p{Regional_Indicator}{2}|[0-9#*]\uFE0F?\u20E3/u.test(name)

/** An image of the user's as an icon (the Apps panel turns an upload into a small WebP / PNG data URL). */
export const isImageIcon = (name?: string | null): boolean => !!name && /^data:image\/(webp|png);base64,[A-Za-z0-9+/=]+$/.test(name)

export function NamedIcon({ name, className, ...props }: { name?: string | null; className?: string } & React.SVGProps<SVGSVGElement>) {
  if (name && isImageIcon(name)) return <img src={name} alt="" aria-hidden draggable={false} className={cn('size-4 shrink-0 rounded-[22%] object-cover', className)} />
  // an emoji: drawn at the size the icon would have (the box takes the size classes, the glyph follows its height)
  if (isEmojiIcon(name))
    return (
      <span aria-hidden className={cn('inline-flex size-4 shrink-0 items-center justify-center leading-none [container-type:size]', className)}>
        <span className="text-[88cqh]">{name}</span>
      </span>
    )
  const key = name?.toLowerCase()
  const Cmp = (key && Object.hasOwn(ICONS, key) && ICONS[key]) || Puzzle // "constructor" is not an icon
  return <Cmp className={cn('size-4', className)} aria-hidden {...(props as object)} />
}
