import { useEffect } from 'react'
import { Link, NavLink, useLocation } from 'react-router-dom'
import { CircleAlert, LoaderCircle, LogOut, Menu, Moon, Settings, Sun } from 'lucide-react'

import { WorkspaceMark } from '@/components/layout/WorkspaceMascot'
import Button from '@/components/ui/Button'
import { Sheet, SheetClose, SheetContent, SheetDescription, SheetTitle, SheetTrigger } from '@/components/ui/Sheet'
import { useCurrentKg } from '@/hooks/useCurrentKg'
import { useImportStatus } from '@/hooks/useImportStatus'
import { isActive, progressText } from '@/lib/importFlow'
import { cn } from '@/lib/utils'

function Navigation({ mobile = false }: { mobile?: boolean }) {
  const [kg] = useCurrentKg()
  const encodedKg = kg ? encodeURIComponent(kg) : ''
  const query = encodedKg ? `?kg=${encodedKg}` : ''
  const tabs = [
    { label: 'Dashboard', to: '/kg', end: true },
    { label: 'Upload', to: `/upload${query}` },
    { label: 'Graph Editor', to: encodedKg ? `/kg/${encodedKg}/graph` : '/kg?pick=graph', pick: !kg },
    { label: 'Versions', to: encodedKg ? `/kg/${encodedKg}/versions` : '/kg?pick=versions', pick: !kg },
    { label: 'Ask KG', to: `/ask${query}` },
    { label: 'Reasoning', to: `/reasoning${query}` }
  ]

  return (
    <nav aria-label="Navigasi utama" className={mobile ? 'flex flex-col gap-1' : 'mx-auto flex max-w-workspace gap-1 px-6'}>
      {tabs.map(({ label, to, end, pick }) => {
        const link = (
          <NavLink
            key={to}
            to={to}
            end={end}
            aria-current={pick ? false : undefined}
            className={({ isActive }) =>
              cn(
                'flex items-center border px-3 font-semibold whitespace-nowrap focus-visible:outline-2 focus-visible:-outline-offset-2',
                mobile ? 'min-h-10 rounded-md' : 'h-9 rounded-t-md border-b-0',
                isActive && !pick
                  ? 'border-border bg-card text-foreground'
                  : 'text-body-text border-transparent hover:bg-card/60'
              )
            }
          >
            {label}
          </NavLink>
        )
        return mobile ? <SheetClose key={to} asChild>{link}</SheetClose> : link
      })}
    </nav>
  )
}

interface AppHeaderProps {
  theme: 'light' | 'dark'
  onToggleTheme: () => void
}

/** Progress of the current KG's import, visible from every page. */
function ImportChip() {
  const [kg] = useCurrentKg()
  const { pathname } = useLocation()
  const { target, reload } = useImportStatus(kg)
  // Polling only runs while a job is active; re-check on navigation so a job
  // started on another page shows up.
  useEffect(() => {
    if (kg) void reload()
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [kg, pathname])
  if (!target || target.step === 'review') return null
  const active = isActive(target.job)
  const failed = target.job.status === 'failed'
  if (!active && !failed) return null
  return (
    <Button variant="ghost" size="sm" asChild tooltip="Lihat progres impor" side="bottom">
      <Link to={target.url} className={failed ? 'text-destructive' : 'text-info'}>
        {failed ? <CircleAlert /> : <LoaderCircle className="animate-spin" />}
        <span className="max-w-40 truncate">{progressText(target)}</span>
      </Link>
    </Button>
  )
}

export default function AppHeader({ theme, onToggleTheme }: AppHeaderProps) {
  const accountActions = (
    <>
      <Button variant="ghost" size="icon" tooltip="Pengaturan" side="bottom"><Settings /></Button>
      <Button variant="ghost" size="icon" tooltip="Keluar" side="bottom"><LogOut /></Button>
    </>
  )

  return (
    <header className="bg-background border-divider shrink-0 border-b">
      <div className="mx-auto grid h-14 max-w-workspace grid-cols-[1fr_auto_1fr] items-center gap-2 px-4 md:flex md:justify-between md:px-6">
        <div className="md:hidden">
          <Sheet>
            <SheetTrigger asChild>
              <Button variant="ghost" size="icon" aria-label="Buka navigasi"><Menu /></Button>
            </SheetTrigger>
            <SheetContent side="left" className="bg-background gap-6 pt-6">
              <div className="flex items-center gap-2 pr-8">
                <WorkspaceMark />
                <SheetTitle className="font-bold">chatKG</SheetTitle>
              </div>
              <SheetDescription className="sr-only">Navigasi chatKG</SheetDescription>
              <Navigation mobile />
              <div className="border-divider mt-auto flex flex-wrap items-center justify-between gap-2 border-t pt-3">
                <p className="text-muted-foreground text-sm">{status}</p>
                <div className="flex items-center">{accountActions}</div>
              </div>
            </SheetContent>
          </Sheet>
        </div>

        <Link to="/kg" className="flex items-center gap-2 rounded-md font-bold whitespace-nowrap focus-visible:outline-2">
          <WorkspaceMark />
          chatKG
        </Link>

        <div className="flex items-center justify-end gap-1">
          <ImportChip />
          <Button variant="ghost" size="icon" tooltip={theme === 'dark' ? 'Mode terang' : 'Mode gelap'} side="bottom" onClick={onToggleTheme}>
            {theme === 'dark' ? <Moon /> : <Sun />}
          </Button>
          <div className="hidden items-center md:flex">{accountActions}</div>
        </div>
      </div>
      <div className="bg-secondary border-divider hidden border-t pt-0.5 md:block">
        <Navigation />
      </div>
    </header>
  )
}
