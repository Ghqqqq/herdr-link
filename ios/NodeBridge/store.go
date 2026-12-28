package main

import (
	"crypto/aes"
	"crypto/cipher"
	"encoding/json"
	"errors"
	"maps"
	"os"
	"path/filepath"
	"slices"
	"sync"

	"tailscale.com/ipn"
)

// A this-device-only Keychain key protects the whole state, including machine
// and profile keys. No plaintext state file, even during an atomic replacement.
type vault struct {
	mu      sync.Mutex
	file    string
	box     cipher.AEAD
	records map[ipn.StateKey][]byte
	failed  bool
}

func openVault(dir string, key []byte) (*vault, error) {
	if len(key) != 32 || !filepath.IsAbs(dir) {
		return nil, errState
	}
	block, err := aes.NewCipher(key)
	if err != nil {
		return nil, errState
	}
	box, err := cipher.NewGCMWithRandomNonce(block)
	if err != nil {
		return nil, errState
	}
	v := &vault{file: filepath.Join(dir, "identity.bin"), box: box, records: make(map[ipn.StateKey][]byte)}
	data, err := os.ReadFile(v.file)
	if errors.Is(err, os.ErrNotExist) {
		return v, nil
	}
	if err != nil {
		return nil, errState
	}
	plain, err := box.Open(nil, nil, data, nil)
	if err != nil || json.Unmarshal(plain, &v.records) != nil || v.records == nil {
		return nil, errState
	}
	return v, nil
}

var errState = errors.New("node state unavailable")

func (*vault) String() string { return "protected node state" }
func (v *vault) ReadState(id ipn.StateKey) ([]byte, error) {
	v.mu.Lock()
	defer v.mu.Unlock()
	if v.failed {
		return nil, errState
	}
	b, ok := v.records[id]
	if !ok {
		return nil, ipn.ErrStateNotExist
	}
	return slices.Clone(b), nil
}
func (v *vault) WriteState(id ipn.StateKey, b []byte) error {
	v.mu.Lock()
	defer v.mu.Unlock()
	if v.failed {
		return errState
	}
	next := maps.Clone(v.records)
	if b == nil {
		delete(next, id)
	} else {
		next[id] = slices.Clone(b)
	}
	plain, err := json.Marshal(next)
	if err != nil {
		return errState
	}
	tmp := v.file + ".next"
	if os.WriteFile(tmp, v.box.Seal(nil, nil, plain, nil), 0600) != nil || os.Rename(tmp, v.file) != nil {
		v.failed = true
		return errState
	}
	v.records = next
	return nil
}
func (v *vault) healthy() bool { v.mu.Lock(); defer v.mu.Unlock(); return !v.failed }
