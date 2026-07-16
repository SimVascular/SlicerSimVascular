/*==============================================================================

  Copyright (c) The Intervention Centre
  Oslo University Hospital, Oslo, Norway. All Rights Reserved.

  See COPYRIGHT.txt
  or http://www.slicer.org/copyright/copyright.txt for details.

  Unless required by applicable law or agreed to in writing, software
  distributed under the License is distributed on an "AS IS" BASIS,
  WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
  See the License for the specific language governing permissions and
  limitations under the License.

  This file was originally developed by Rafael Palomar (The Intervention Centre,
  Oslo University Hospital) and was supported by The Research Council of Norway
  through the ALive project (grant nr. 311393).

==============================================================================*/

#include "vtkSlicerCircleRepresentation3D.h"

#include "vtkMRMLMarkupsCircleNode.h"

// VTK includes
#include <vtkActor.h>
#include <vtkLineSource.h>
#include <vtkPolyDataMapper.h>
#include <vtkRegularPolygonSource.h>

//------------------------------------------------------------------------------
vtkStandardNewMacro(vtkSlicerCircleRepresentation3D);

//------------------------------------------------------------------------------
vtkSlicerCircleRepresentation3D::vtkSlicerCircleRepresentation3D()
{
  this->CircleSource = vtkSmartPointer<vtkRegularPolygonSource>::New();
  this->CircleSource->SetNumberOfSides(vtkSlicerCircleRepresentation3D::CircleResolution);
  this->CircleSource->GeneratePolygonOff();
  this->CircleSource->GeneratePolylineOn();

  this->CircleMapper = vtkSmartPointer<vtkPolyDataMapper>::New();
  this->CircleMapper->SetInputConnection(this->CircleSource->GetOutputPort());

  this->CircleActor = vtkSmartPointer<vtkActor>::New();
  this->CircleActor->SetMapper(this->CircleMapper);

  this->RadiusSource = vtkSmartPointer<vtkLineSource>::New();

  this->RadiusMapper = vtkSmartPointer<vtkPolyDataMapper>::New();
  this->RadiusMapper->SetInputConnection(this->RadiusSource->GetOutputPort());

  this->RadiusActor = vtkSmartPointer<vtkActor>::New();
  this->RadiusActor->SetMapper(this->RadiusMapper);
}

//------------------------------------------------------------------------------
vtkSlicerCircleRepresentation3D::~vtkSlicerCircleRepresentation3D() = default;

//------------------------------------------------------------------------------
void vtkSlicerCircleRepresentation3D::PrintSelf(ostream& os, vtkIndent indent)
{
  Superclass::PrintSelf(os, indent);
}

//------------------------------------------------------------------------------
void vtkSlicerCircleRepresentation3D::GetActors(vtkPropCollection* pc)
{
  this->Superclass::GetActors(pc);
  this->CircleActor->GetActors(pc);
  this->RadiusActor->GetActors(pc);
}

//------------------------------------------------------------------------------
void vtkSlicerCircleRepresentation3D::ReleaseGraphicsResources(vtkWindow* win)
{
  this->Superclass::ReleaseGraphicsResources(win);
  this->CircleActor->ReleaseGraphicsResources(win);
  this->RadiusActor->ReleaseGraphicsResources(win);
}

//------------------------------------------------------------------------------
int vtkSlicerCircleRepresentation3D::RenderOverlay(vtkViewport* viewport)
{
  int count = this->Superclass::RenderOverlay(viewport);
  if (this->CircleActor->GetVisibility())
  {
    count += this->CircleActor->RenderOverlay(viewport);
  }
  if (this->RadiusActor->GetVisibility())
  {
    count += this->RadiusActor->RenderOverlay(viewport);
  }
  return count;
}

//------------------------------------------------------------------------------
int vtkSlicerCircleRepresentation3D::RenderOpaqueGeometry(vtkViewport* viewport)
{
  int count = this->Superclass::RenderOpaqueGeometry(viewport);
  if (this->CircleActor->GetVisibility())
  {
    count += this->CircleActor->RenderOpaqueGeometry(viewport);
  }
  if (this->RadiusActor->GetVisibility())
  {
    count += this->RadiusActor->RenderOpaqueGeometry(viewport);
  }
  return count;
}

//------------------------------------------------------------------------------
int vtkSlicerCircleRepresentation3D::RenderTranslucentPolygonalGeometry(vtkViewport* viewport)
{
  int count = this->Superclass::RenderTranslucentPolygonalGeometry(viewport);
  if (this->CircleActor->GetVisibility())
  {
    this->CircleActor->SetPropertyKeys(this->GetPropertyKeys());
    count += this->CircleActor->RenderTranslucentPolygonalGeometry(viewport);
  }
  if (this->RadiusActor->GetVisibility())
  {
    this->RadiusActor->SetPropertyKeys(this->GetPropertyKeys());
    count += this->RadiusActor->RenderTranslucentPolygonalGeometry(viewport);
  }
  return count;
}

//------------------------------------------------------------------------------
vtkTypeBool vtkSlicerCircleRepresentation3D::HasTranslucentPolygonalGeometry()
{
  if (this->Superclass::HasTranslucentPolygonalGeometry())
  {
    return true;
  }

  if (this->CircleActor->GetVisibility() && //
      this->CircleActor->HasTranslucentPolygonalGeometry())
  {
    return true;
  }

  if (this->RadiusActor->GetVisibility() && //
      this->RadiusActor->HasTranslucentPolygonalGeometry())
  {
    return true;
  }

  return false;
}

//----------------------------------------------------------------------
void vtkSlicerCircleRepresentation3D::UpdateFromMRML(vtkMRMLNode* caller, unsigned long event, void* callData /*=nullptr*/)
{
  this->Superclass::UpdateFromMRML(caller, event, callData);

  this->NeedToRenderOn();

  vtkMRMLMarkupsCircleNode* circleNode = vtkMRMLMarkupsCircleNode::SafeDownCast(this->GetMarkupsNode());
  if (!circleNode || //
      circleNode->GetNumberOfDefinedControlPoints(true) != circleNode->GetRequiredNumberOfControlPoints() || //
      !this->IsDisplayable())
  {
    this->CircleActor->SetVisibility(false);
    this->RadiusActor->SetVisibility(false);
    return;
  }

  this->BuildCircleGeometry();
  this->CircleActor->SetVisibility(true);
  this->RadiusActor->SetVisibility(true);
}

//------------------------------------------------------------------------------
void vtkSlicerCircleRepresentation3D::BuildCircleGeometry()
{
  vtkMRMLMarkupsCircleNode* circleNode = vtkMRMLMarkupsCircleNode::SafeDownCast(this->GetMarkupsNode());
  if (!circleNode)
  {
    return;
  }

  double center[3] = { 0.0 };
  circleNode->GetCenterWorld(center);

  double normal[3] = { 0.0 };
  circleNode->GetNormalWorld(normal);

  double radiusPoint[3] = { 0.0 };
  circleNode->GetNthControlPointPositionWorld(1, radiusPoint);

  this->CircleSource->SetCenter(center);
  this->CircleSource->SetNormal(normal);
  this->CircleSource->SetRadius(circleNode->GetRadiusWorld());

  this->RadiusSource->SetPoint1(center);
  this->RadiusSource->SetPoint2(radiusPoint);
}
