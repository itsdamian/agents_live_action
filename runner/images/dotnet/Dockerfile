# Sandbox image for the C# execution template: the .NET SDK with the xUnit packages already restored,
# because the sandbox has no network.
# Build:  docker build -t ala-sandbox-dotnet:10-1 runner/images/dotnet
# To support more packages, add them to warmup/Warm.csproj and change the tag.
FROM mcr.microsoft.com/dotnet/sdk:10.0@sha256:20ea3ff66cb468380b277c332b64cf816a385e44179a11f43fbd9385de4b0f60

ENV NUGET_PACKAGES=/opt/nuget
COPY warmup /tmp/warmup
RUN cd /tmp/warmup && dotnet test --nologo && rm -rf /tmp/* && chmod -R a+rX /opt/nuget
