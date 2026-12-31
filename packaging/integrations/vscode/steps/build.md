```bash
loadcap run -- npm run build
```

It says how many cores and how much memory it takes. Builds that fit run side by side, the others wait. If loadcap can't be
reached, your command still runs.

On a big computer none may have to wait. To see your own take turns, type `loadcap limits --jobs 1`, and afterwards
`loadcap limits --jobs off`.
