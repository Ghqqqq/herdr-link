package main

import (
	"context"
	"slices"
	"testing"
	"time"

	"github.com/coder/websocket"
)

func TestTroubleOnEitherCurrentIdentity(t *testing.T) {
	g := nodeGateway(t, newTestNodes())
	g.v2.command = newV2Gateway(t).v2.command
	g.owner.Second = "nSecond"
	request := `{"type":"trouble.put","nonce":"trouble1","app":"3.4.0 (17)","items":[{"at":1790000000000,"kind":"hang","stage":"main","ms":250}]}`
	var previous *websocket.Conn
	for _, addr := range []string{mainAddr, secondAddr, mainAddr} {
		c := dialLiveFrom(t, g, "v2", addr)
		readV2(t, c, "welcome")
		if previous != nil {
			closedV2(t, previous)
			ctx, cancel := context.WithTimeout(t.Context(), time.Second)
			err := previous.Write(ctx, websocket.MessageText, []byte(request))
			cancel()
			if err == nil {
				t.Fatal("replaced connection could still submit a batch")
			}
		}
		// The echo worker lets us exercise the host's real welcome filter.
		sendV2(t, c, `{"type":"welcome","features":["trouble.put","node.allow"]}`)
		features := readV2(t, c, "welcome")["features"].([]any)
		if !slices.Contains(features, "trouble.put") || slices.Contains(features, "node.allow") != (addr == mainAddr) {
			t.Fatalf("unexpected features %v", features)
		}
		sendV2(t, c, request)
		if answer := readV2(t, c, "trouble.put"); answer["nonce"] != "trouble1" || answer["items"] == nil {
			t.Fatal("lost batch or correlation")
		}
		previous = c
	}
}
