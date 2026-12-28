import Darwin
import Foundation

/// What the phone itself knows about its way to the Mac. Tells “Tailscale is
/// off here” from “the Mac does not answer”, which nobody can guess otherwise.
/// Reads the addresses of the phone, sends nothing.
enum PhoneNetwork: Equatable {
    /// Neither Wi-Fi nor mobile data.
    case offline
    /// Online, but Tailscale has no address on this phone.
    case noTailscale
    /// Tailscale is on. Its address on this phone.
    case ready(String)

    struct Address: Equatable {
        var interface: String
        var ip: String
    }

    /// Mobile networks use the same range as Tailscale, so only tunnels count.
    init(_ addresses: [Address]) {
        if let own = addresses.first(where: { $0.interface.hasPrefix("utun") && PrivateMac($0.ip) != nil }) {
            self = .ready(own.ip)
        } else {
            self = addresses.contains { $0.interface.hasPrefix("en") || $0.interface.hasPrefix("pdp_ip") } ? .noTailscale : .offline
        }
    }

    static var now: PhoneNetwork {
        #if DEBUG && targetEnvironment(simulator)
        // The simulator sees the addresses of this Mac.
        if let rehearsed = Rehearsal.phone { return rehearsed }
        #endif
        return PhoneNetwork(read())
    }

    private static func read() -> [Address] {
        var list: [Address] = []
        var first: UnsafeMutablePointer<ifaddrs>?
        guard getifaddrs(&first) == 0 else { return [] }
        defer { freeifaddrs(first) }
        var next = first
        while let item = next?.pointee {
            next = item.ifa_next
            guard let address = item.ifa_addr, item.ifa_flags & UInt32(IFF_UP | IFF_RUNNING) == UInt32(IFF_UP | IFF_RUNNING),
                  item.ifa_flags & UInt32(IFF_LOOPBACK) == 0 else { continue }
            let family = Int32(address.pointee.sa_family)
            guard family == AF_INET || family == AF_INET6 else { continue }
            var host = [CChar](repeating: 0, count: Int(NI_MAXHOST))
            guard getnameinfo(address, socklen_t(address.pointee.sa_len), &host, socklen_t(host.count), nil, 0, NI_NUMERICHOST) == 0 else { continue }
            let ip = String(cString: host)
            // Every interface has a link-local address, with or without a network.
            if ip.hasPrefix("fe80") || ip.hasPrefix("169.254.") { continue }
            list.append(Address(interface: String(cString: item.ifa_name), ip: ip))
        }
        return list
    }
}
