// The same as busy-binary.rs in Go: go run busy-binary.go plain FOLDER SECONDS
package main

import (
	"errors"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"strconv"
	"sync"
	"sync/atomic"
	"syscall"
	"time"
)

func write(path string) {
	if err := os.WriteFile(path, []byte("#!/bin/sh\nexit 0\n"), 0o755); err != nil {
		panic(err)
	}
}

func main() {
	kind, dir := os.Args[1], os.Args[2]
	secs, _ := strconv.ParseFloat(os.Args[3], 64)
	end := time.Now().Add(time.Duration(secs * float64(time.Second)))
	var runs, busy, other, retried atomic.Int64
	var wg sync.WaitGroup
	workers := 8
	if kind == "one-thread" {
		workers = 1
	}
	for t := range workers {
		wg.Add(1)
		go func() {
			defer wg.Done()
			for n := 0; time.Now().Before(end); n++ {
				path := filepath.Join(dir, fmt.Sprintf("%d-%d", t, n))
				part := path + ".part"
				switch kind {
				case "rename":
					write(part)
					if err := os.Rename(part, path); err != nil {
						panic(err)
					}
				case "copy":
					write(part)
					if err := exec.Command("/bin/cp", part, path).Run(); err != nil {
						panic(err)
					}
				case "lock":
					syscall.ForkLock.RLock()
					write(path)
					syscall.ForkLock.RUnlock()
				default:
					write(path)
				}
				start := func() error {
					if kind == "shell" {
						return exec.Command("/bin/sh", path).Run()
					}
					return exec.Command(path).Run()
				}
				err := start()
				for i := 0; kind == "retry" && i < 100 && errors.Is(err, syscall.ETXTBSY); i++ {
					retried.Add(1)
					time.Sleep(10 * time.Millisecond)
					err = start()
				}
				runs.Add(1)
				if errors.Is(err, syscall.ETXTBSY) {
					if busy.Add(1) == 1 {
						fmt.Fprintln(os.Stderr, err)
					}
				} else if err != nil {
					other.Add(1)
					fmt.Fprintln(os.Stderr, err)
				}
				os.Remove(path)
				os.Remove(part)
			}
		}()
	}
	wg.Wait()
	fmt.Printf("%s: starts %d busy %d other %d retries %d\n", kind, runs.Load(), busy.Load(), other.Load(), retried.Load())
}
