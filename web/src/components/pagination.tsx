import { useMemo } from 'react'
import { useInfiniteQuery } from '@tanstack/react-query'
import type { Page } from '../api'

export function usePagedList<T extends { id: string }>(queryKey: string[], load: (cursor: string | null) => Promise<Page<T>>, refetchInterval?:number) {
  const query = useInfiniteQuery({
    queryKey,
    initialPageParam: null as string | null,
    queryFn: ({ pageParam }) => load(pageParam),
    getNextPageParam: page => page.next_cursor,
    refetchInterval,
  })
  const items = useMemo(() => {
    const byId = new Map<string, T>()
    for (const page of query.data?.pages ?? []) {
      for (const row of page.items) byId.set(row.id, row)
    }
    return Array.from(byId.values())
  }, [query.data])
  return { ...query, items }
}

type Paging = { hasNextPage: boolean; isFetching: boolean; fetchNextPage: () => Promise<unknown> }

export function LoadMore({ list, label }: { list: Paging; label: string }) {
  if (!list.hasNextPage) return null
  return <button type="button" className="btn sm" disabled={list.isFetching}
    onClick={() => void list.fetchNextPage()}>{label}</button>
}
