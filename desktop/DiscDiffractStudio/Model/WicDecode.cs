using System.Drawing.Imaging;
using System.Runtime.InteropServices;

namespace DiscDiffractStudio.Model;

/// <summary>A JPEG read at a half, a quarter or an eighth of its size straight from the file (the Windows Imaging
/// Component's own scaled decoding, as PIL's draft does): a 6000 x 4000 camera photo then takes a
/// fraction of the time GDI+ needs for the full picture. Anything it cannot do returns null, and the caller reads the
/// picture the ordinary way.</summary>
internal static class WicDecode
{
    static readonly Guid ClsidFactory = new("cacaf262-9370-4615-a13b-9f5539da4c0a");
    static readonly Guid Bgr24 = new("6fddc324-4e03-4bfe-b185-3d77768dc90c");
    static readonly Guid Bgr32 = new("6fddc324-4e03-4bfe-b185-3d77768dc90e");
    static readonly Guid Bgra32 = new("6fddc324-4e03-4bfe-b185-3d77768dc90f");
    static readonly Guid JpegContainer = new("19e4a5aa-5662-4fc5-a0c0-1758028e1057");

    [ComImport, Guid("ec5ec8a9-c395-4314-9c77-54d7a935ff70"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    interface IWICImagingFactory
    {
        [PreserveSig] int CreateDecoderFromFilename([MarshalAs(UnmanagedType.LPWStr)] string name, IntPtr vendor, uint access, int options, out IWICBitmapDecoder decoder);
    }

    [ComImport, Guid("9EDDE9E7-8DEE-47ea-99DF-E6FAF2ED44BF"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    interface IWICBitmapDecoder
    {
        [PreserveSig] int QueryCapability(IntPtr stream, out uint capability);
        [PreserveSig] int Initialize(IntPtr stream, int options);
        [PreserveSig] int GetContainerFormat(out Guid format);
        [PreserveSig] int GetDecoderInfo(out IntPtr info);
        [PreserveSig] int CopyPalette(IntPtr palette);
        [PreserveSig] int GetMetadataQueryReader(out IntPtr reader);
        [PreserveSig] int GetPreview(out IntPtr source);
        [PreserveSig] int GetColorContexts(uint count, IntPtr contexts, out uint actual);
        [PreserveSig] int GetThumbnail(out IntPtr thumbnail);
        [PreserveSig] int GetFrameCount(out uint count);
        [PreserveSig] int GetFrame(uint index, out IWICBitmapFrameDecode frame);
    }

    [ComImport, Guid("3B16811B-6A43-4ec9-A813-3D930C13B940"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    interface IWICBitmapFrameDecode
    {
        [PreserveSig] int GetSize(out uint width, out uint height);
    }

    [ComImport, Guid("3B16811B-6A43-4ec9-B713-3D5A0C13B940"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    interface IWICBitmapSourceTransform
    {
        [PreserveSig] int CopyPixels(IntPtr rect, uint width, uint height, ref Guid format, int transform, uint stride, uint size, IntPtr buffer);
        [PreserveSig] int GetClosestSize(ref uint width, ref uint height);
        [PreserveSig] int GetClosestPixelFormat(ref Guid format);
    }

    static IWICImagingFactory? factory;
    static bool broken;

    static IWICImagingFactory? Factory()
    {
        if (broken) return null;
        try
        {
            return factory ??= (IWICImagingFactory)Activator.CreateInstance(Type.GetTypeFromCLSID(ClsidFactory, true)!)!;
        }
        catch (Exception)
        {
            broken = true;
            return null;
        }
    }

    /// <summary>A JPEG made smaller while it is read: the largest of 1/8, 1/4, 1/2 that keeps the longer side at
    /// least `minLong` pixels (null when the whole picture is needed, or when it cannot be done this way). `width`,
    /// `height`: the picture's own size.</summary>
    public static Bitmap? ScaledJpeg(string path, int minLong, out int width, out int height)
    {
        width = height = 0;
        string ext = Path.GetExtension(path).ToLowerInvariant();
        if (ext is not (".jpg" or ".jpeg" or ".jpe" or ".jfif")) return null;
        var f = Factory();
        if (f is null) return null;
        IWICBitmapDecoder? decoder = null;
        IWICBitmapFrameDecode? frame = null;
        try
        {
            if (f.CreateDecoderFromFilename(path, IntPtr.Zero, 0x80000000, 0, out decoder) < 0 || decoder is null) return null;
            if (decoder.GetContainerFormat(out var container) < 0 || container != JpegContainer) return null;
            if (decoder.GetFrame(0, out frame) < 0 || frame is null) return null;
            if (frame.GetSize(out uint w, out uint h) < 0 || w == 0 || h == 0) return null;
            width = (int)w;
            height = (int)h;
            int scale = 8;
            while (scale > 1 && Math.Max(w, h) / scale < minLong) scale /= 2;
            if (scale == 1) return null;                                  // the whole picture is needed: GDI+ reads it
            if (frame is not IWICBitmapSourceTransform transform) return null;
            uint sw = (uint)Math.Max(1, (w + scale - 1) / scale), sh = (uint)Math.Max(1, (h + scale - 1) / scale);
            if (transform.GetClosestSize(ref sw, ref sh) < 0 || sw == 0 || sh == 0 || sw >= w) return null;
            var format = Bgr32;
            if (transform.GetClosestPixelFormat(ref format) < 0) return null;
            if (format != Bgr24 && format != Bgr32 && format != Bgra32) return null;
            int bpp = format == Bgr24 ? 3 : 4;
            var bmp = new Bitmap((int)sw, (int)sh, bpp == 3 ? PixelFormat.Format24bppRgb : PixelFormat.Format32bppRgb);
            var data = bmp.LockBits(new Rectangle(0, 0, bmp.Width, bmp.Height), ImageLockMode.WriteOnly, bmp.PixelFormat);
            int hr;
            try
            {
                hr = transform.CopyPixels(IntPtr.Zero, sw, sh, ref format, 0, (uint)data.Stride, (uint)(data.Stride * (int)sh), data.Scan0);
            }
            finally { bmp.UnlockBits(data); }
            if (hr < 0)
            {
                bmp.Dispose();
                return null;
            }
            return bmp;
        }
        catch (Exception)
        {
            return null;
        }
        finally
        {
            if (frame is not null) Marshal.ReleaseComObject(frame);
            if (decoder is not null) Marshal.ReleaseComObject(decoder);
        }
    }
}
