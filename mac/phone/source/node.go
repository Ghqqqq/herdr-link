package main

import (
	"context"
	"encoding/json"
	"errors"
	"net/netip"
	"path/filepath"
	"regexp"
	"slices"
	"time"

	"tailscale.com/client/local"
	"tailscale.com/client/tailscale/apitype"
	"tailscale.com/ipn/ipnstate"
	"tailscale.com/net/tsaddr"
	"tailscale.com/tailcfg"
)

type nodeAPI interface {
	Status(context.Context) (*ipnstate.Status, error)
	WhoIs(context.Context, string) (*apitype.WhoIsResponse, error)
}

// The bridge and its files belong to the original grant across both paths.
func (p permission) primary() permission {
	p.Second = ""
	return p
}

func (h *hub) presentLocked(id string) bool {
	return id != "" && h.peers[id].ID == id
}

func (h *hub) authorizedLocked(id string) bool {
	return h.online && h.Enabled && h.Owner != 0 && h.user == h.Owner && h.Device != "" &&
		(id == h.Device || id == h.Second) && h.presentLocked(id)
}

func (h *hub) checkOwnerLocked(s *ipnstate.Status) {
	if s != nil && s.Self != nil && s.Self.UserID != 0 && h.Owner != 0 && s.Self.UserID != h.Owner {
		h.changeLocked(control{Action: "revoke"})
		h.notify()
	}
}

func (h *hub) setSecondLocked(id string) error {
	if h.Second == id {
		return nil
	}
	next := h.permission
	next.Second = id
	if err := writePrivate(filepath.Join(h.root, "access.json"), next); err != nil {
		return err
	}
	h.permission = next
	h.access.policy++
	if h.webCancel != nil && !h.authorizedLocked(h.webPeer) {
		h.webCancel()
	}
	h.resetCheckLocked()
	h.info = ""
	h.notify()
	return nil
}

func statusOwner(s *ipnstate.Status, owner tailcfg.UserID) bool {
	return s != nil && s.BackendState == "Running" && s.Self != nil && s.Self.ID != "" &&
		owner != 0 && s.Self.UserID == owner && !s.Self.IsTagged()
}

func uniquePeer(s *ipnstate.Status, id string) *ipnstate.PeerStatus {
	if s == nil || id == "" {
		return nil
	}
	var peer *ipnstate.PeerStatus
	for _, p := range s.Peer {
		if p != nil && string(p.ID) == id {
			if peer != nil {
				return nil
			}
			peer = p
		}
	}
	return peer
}

// Prefer IPv4 for the host's HTTP listener even if Status lists IPv6 first.
func phoneAddress(p *ipnstate.PeerStatus) netip.Addr {
	var addr netip.Addr
	for _, ip := range p.TailscaleIPs {
		if !tsaddr.IsTailscaleIP(ip) || ip.Zone() != "" {
			continue
		}
		addr = ip.Unmap()
		if addr.Is4() {
			break
		}
	}
	return addr
}

func phoneDevice(p *ipnstate.PeerStatus) device {
	d := device{ID: string(p.ID), Name: p.HostName, Online: p.Online}
	if ip := phoneAddress(p); ip.IsValid() {
		d.IP = ip.String()
	}
	return d
}

type nodeProof struct {
	peer *ipnstate.PeerStatus
	who  *apitype.WhoIsResponse
	ip   netip.Addr
}

func eligibleNode(n tailcfg.NodeView, user, owner tailcfg.UserID) bool {
	return owner != 0 && user == owner && n.Valid() && n.User() == owner && n.Sharer() == 0 &&
		!n.IsTagged() && !n.Expired() && (n.KeyExpiry().IsZero() || time.Now().Before(n.KeyExpiry())) &&
		n.Hostinfo().Valid() && !n.Hostinfo().ShareeNode() && phoneOS(n.Hostinfo().OS())
}

// AllowedIPs may describe an entire routed subnet. Require a host address
// assigned to this node in both representations.
func (p nodeProof) valid(owner tailcfg.UserID) bool {
	if !eligible(p.peer, owner) || !tsaddr.IsTailscaleIP(p.ip) || !slices.Contains(p.peer.TailscaleIPs, p.ip) ||
		p.who == nil || p.who.Node == nil || p.who.UserProfile == nil {
		return false
	}
	n := p.who.Node
	return n.StableID == p.peer.ID && n.ID == p.peer.NodeID && n.Key == p.peer.PublicKey &&
		eligibleNode(n.View(), p.who.UserProfile.ID, owner) &&
		slices.Contains(n.Addresses, netip.PrefixFrom(p.ip, p.ip.BitLen()))
}

func (h *hub) isPhoneIP(ip string) bool {
	h.Lock()
	defer h.Unlock()
	return ip != "" && (h.authorizedLocked(h.Device) && h.peers[h.Device].IP == ip ||
		h.authorizedLocked(h.Second) && h.peers[h.Second].IP == ip)
}

func remoteIP(remote string) netip.Addr {
	ap, err := netip.ParseAddrPort(remote)
	if err != nil || ap.Addr().Zone() != "" {
		return netip.Addr{}
	}
	return ap.Addr().Unmap()
}

// An upgrade, a reconnect and a tunnel must each prove their own identity.
// An inconclusive LocalAPI call closes the socket but allows a short recovery.
func (h *hub) verifyNode(ctx context.Context, api nodeAPI, remote string) (string, nodeAccess) {
	ip := remoteIP(remote)
	if !tsaddr.IsTailscaleIP(ip) || ip.Is4() && !h.isPhoneIP(ip.String()) {
		return "", accessDenied
	}
	h.Lock()
	grant, generation := h.permission, h.access.policy
	enabled := h.authorizedLocked(grant.Device) || h.authorizedLocked(grant.Second)
	h.Unlock()
	if !enabled {
		return "", accessDenied
	}
	call, cancel := context.WithTimeout(ctx, 5*time.Second)
	defer cancel()
	s, err := api.Status(call)
	if err != nil || s == nil {
		return "", accessUnknown
	}
	if !statusOwner(s, grant.Owner) {
		h.Lock()
		if generation == h.access.policy {
			h.checkOwnerLocked(s)
		}
		h.Unlock()
		return "", accessDenied
	}
	who, err := api.WhoIs(call, remote)
	if errors.Is(err, local.ErrPeerNotFound) {
		return "", accessDenied
	}
	if err != nil || who == nil || who.Node == nil || who.UserProfile == nil {
		return "", accessUnknown
	}
	id := string(who.Node.StableID)
	proof := nodeProof{uniquePeer(s, id), who, ip}
	h.Lock()
	defer h.Unlock()
	if call.Err() != nil || generation != h.access.policy || !h.authorizedLocked(id) ||
		h.self != string(s.Self.ID) || id == h.self || ip.Is4() && h.peers[id].IP != ip.String() || !proof.valid(grant.Owner) {
		return "", accessDenied
	}
	return id, accessAllowed
}

var stableID = regexp.MustCompile(`^[A-Za-z0-9_-]{1,128}$`)

type nodeRequest struct {
	nonce, candidate string
	conn             uint64
	grant            permission
	generation       accessGeneration
	self, remote     string
	source, target   device
	changed          bool
}

func (r *nodeRequest) matchesLocked(h *hub) bool {
	return !r.changed && h.access == r.generation && r.grant == h.permission && h.authorizedLocked(r.grant.Device) &&
		h.self == r.self && h.webSerial == r.conn && h.webPeer == r.grant.Device &&
		h.peers[r.grant.Device] == r.source && h.peers[r.candidate] == r.target
}

func (c *live2Conn) nodeReply(r *nodeRequest, code string) {
	m := map[string]any{"nonce": r.nonce, "stableID": r.candidate}
	if code == "" {
		c.sendWeb("node.allowed", m)
	} else {
		m["code"] = code
		c.sendWeb("node.error", m)
	}
}

func (c *live2Conn) allowNode(m live2Message) bool {
	var r nodeRequest
	if len(m) != 3 || json.Unmarshal(m["nonce"], &r.nonce) != nil || !putNonce.MatchString(r.nonce) ||
		json.Unmarshal(m["stableID"], &r.candidate) != nil || !stableID.MatchString(r.candidate) {
		return false
	}
	h := c.worker.h
	h.Lock()
	defer h.Unlock()
	if !c.currentLocked() {
		return true
	}
	if c.nodes == nil || c.peer != h.Device || h.webPeer != h.Device || c.remote == "" {
		c.nodeReply(&r, "forbidden")
		return true
	}
	// Never evict an old nonce and allow a replay to undo a replacement.
	if c.nodeNonces[r.nonce] {
		c.nodeReply(&r, "changed")
		return true
	}
	if len(c.nodeNonces) >= 256 {
		c.nodeReply(&r, "busy")
		return true
	}
	if c.nodeNonces == nil {
		c.nodeNonces = make(map[string]bool)
	}
	c.nodeNonces[r.nonce] = true
	if r.candidate == h.Device || r.candidate == h.self {
		c.nodeReply(&r, "forbidden")
		return true
	}
	if h.pendingNode != nil || time.Now().Before(h.nextNode) {
		c.nodeReply(&r, "busy")
		return true
	}
	h.nextNode = time.Now().Add(time.Second)
	r.conn, r.grant, r.generation = c.id, h.permission, h.access
	r.remote, r.self = c.remote, h.self
	r.source, r.target = h.peers[h.Device], h.peers[r.candidate]
	h.pendingNode = &r
	// Keep reading so disconnects and overlapping requests are observed.
	go c.enroll(&r)
	return true
}

type nodeEvidence struct {
	status         *ipnstate.Status
	source, target nodeProof
}

func (r *nodeRequest) lookup(ctx context.Context, api nodeAPI, evidence *nodeEvidence) string {
	s, err := api.Status(ctx)
	if err != nil || s == nil {
		return "busy"
	}
	evidence.status = s
	if !statusOwner(s, r.grant.Owner) || string(s.Self.ID) != r.self || string(s.Self.ID) == r.candidate {
		return "forbidden"
	}
	source, target := &evidence.source, &evidence.target
	source.ip = remoteIP(r.remote)
	source.peer = uniquePeer(s, r.grant.Device)
	source.who, err = api.WhoIs(ctx, r.remote)
	if err != nil || !source.valid(r.grant.Owner) {
		return "forbidden"
	}
	target.peer = uniquePeer(s, r.candidate)
	if target.peer == nil {
		return "notVisible"
	}
	target.ip = phoneAddress(target.peer)
	if !target.ip.IsValid() {
		return "notVisible"
	}
	target.who, err = api.WhoIs(ctx, target.ip.String())
	if err != nil {
		return "notVisible"
	}
	if target.ip == source.ip || !target.valid(r.grant.Owner) {
		return "ineligible"
	}
	return ""
}

func (c *live2Conn) enroll(r *nodeRequest) {
	ctx, cancel := context.WithTimeout(c.ctx, 5*time.Second)
	defer cancel()
	var evidence nodeEvidence
	code := r.lookup(ctx, c.nodes, &evidence)
	h := c.worker.h
	h.Lock()
	defer h.Unlock()
	h.pendingNode = nil
	if h.access == r.generation && c.currentLocked() {
		h.checkOwnerLocked(evidence.status)
	}
	if !c.currentLocked() {
		return
	}
	switch {
	case !r.matchesLocked(h) || c.remote != r.remote || c.peer != r.grant.Device:
		code = "changed"
	case ctx.Err() != nil:
		code = "busy"
	case code == "":
		source, target := evidence.source, evidence.target
		if !statusOwner(evidence.status, h.Owner) || string(evidence.status.Self.ID) != r.self ||
			!source.valid(h.Owner) || !target.valid(h.Owner) ||
			uniquePeer(evidence.status, h.Device) != source.peer || uniquePeer(evidence.status, r.candidate) != target.peer ||
			(r.target.ID != "" && r.target.IP != target.ip.String()) || r.source.IP != source.ip.String() {
			code = "changed"
		} else if err := h.setSecondLocked(r.candidate); err != nil {
			code = "storage"
		} else if r.target.ID == "" {
			// The embedded node may have joined since the last host poll.
			h.peers[r.candidate] = phoneDevice(target.peer)
		}
	}
	c.nodeReply(r, code)
}
